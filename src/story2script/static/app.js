const titleInput = document.querySelector("#titleInput");
const genreInput = document.querySelector("#genreInput");
const adaptationTypeInput = document.querySelector("#adaptationTypeInput");
const customFormInput = document.querySelector("#customFormInput");
const creativeGoalInput = document.querySelector("#creativeGoalInput");
const convertModeInput = document.querySelector("#convertModeInput");
const novelInput = document.querySelector("#novelInput");
const chapterView = document.querySelector("#chapterView");
const novelEditViewButton = document.querySelector("#novelEditViewButton");
const novelChapterViewButton = document.querySelector("#novelChapterViewButton");
const yamlOutput = document.querySelector("#yamlOutput");
const scriptPreview = document.querySelector("#scriptPreview");
const previewViewButton = document.querySelector("#previewViewButton");
const sourceViewButton = document.querySelector("#sourceViewButton");
const emptyState = document.querySelector("#emptyState");
const message = document.querySelector("#message");
const conversionProgress = document.querySelector("#conversionProgress");
const conversionProgressStage = document.querySelector("#conversionProgressStage");
const conversionProgressPercent = document.querySelector("#conversionProgressPercent");
const conversionProgressBar = document.querySelector("#conversionProgressBar");
const conversionProgressMessage = document.querySelector("#conversionProgressMessage");

let currentScriptView = "preview";
let currentNovelView = "edit";
let latestScreenplay = null;
let latestReviewReport = null;
// 场景 ID 从输入框变成内部状态：点剧本里的 SCENE 徽章切换，chip 显示当前值。
let currentSceneId = "scene-1";
// 流式渲染状态：已追加的场景数、人物 id→名字映射（来自 meta 事件）、
// 以及表头里那个"N 场"标签的引用（逐场就地更新，不重画表头）。
let streamedSceneCount = 0;
let streamedNames = new Map();
let sceneCountTag = null;
// 有场景流进来后，预览里已经有内容可看，即使 yaml_text 还没到。
let hasStreamedContent = false;
// 对话历史由前端持有并随请求回传（服务端无状态），照 renderTeamMessages 的风格全量重渲染。
const chatMessages = [];
const conversionPollIntervalMs = 1000;
const conversionMaxPolls = 720;
const convertButton = document.querySelector("#convertButton");
const analyzeCharactersButton = document.querySelector("#analyzeCharactersButton");
const importNovelFileButton = document.querySelector("#importNovelFileButton");
const novelFileInput = document.querySelector("#novelFileInput");
const chatModeInput = document.querySelector("#chatModeInput");
const chatModeHint = document.querySelector("#chatModeHint");
const chatInput = document.querySelector("#chatInput");
const chatSendButton = document.querySelector("#chatSendButton");
const chatLog = document.querySelector("#chatLog");
const chatSceneChip = document.querySelector("#chatSceneChip");
const enableReviewInput = document.querySelector("#enableReviewInput");
const reviewModeInput = document.querySelector("#reviewModeInput");
const reviewThresholdInput = document.querySelector("#reviewThresholdInput");
const reviewAutoFixInput = document.querySelector("#reviewAutoFixInput");
const runReviewButton = document.querySelector("#runReviewButton");
const downloadReviewReportButton = document.querySelector("#downloadReviewReportButton");
const profileGrid = document.querySelector("#profileGrid");
const profileEmptyState = document.querySelector("#profileEmptyState");
const viewWorkbench = document.querySelector("#viewWorkbench");
const viewProfiles = document.querySelector("#viewProfiles");
const viewAgents = document.querySelector("#viewAgents");
const viewMetrics = document.querySelector("#viewMetrics");
const viewProviders = document.querySelector("#viewProviders");
const viewWorkbenchButton = document.querySelector("#viewWorkbenchButton");
const viewProfilesButton = document.querySelector("#viewProfilesButton");
const viewMetricsButton = document.querySelector("#viewMetricsButton");
const viewProvidersButton = document.querySelector("#viewProvidersButton");

const reanalyzeCharactersButton = document.querySelector("#reanalyzeCharactersButton");
const screenplayStatusText = document.querySelector("#screenplayStatusText");
const backToWorkbenchButton = document.querySelector("#backToWorkbenchButton");
const agentPollIntervalMs = 1000;
const agentMaxPolls = 720;
const supportedTextNovelFileExtensions = [".txt", ".text", ".md", ".markdown", ".csv", ".log"];
const unsupportedEbookFileExtensions = [".mobi", ".azw", ".azw3"];

function setMessage(text, isError = false) {
  message.textContent = text;
  message.style.color = isError ? "#c33b26" : "";
}

function sleep(ms) {
  return new Promise((resolve) => {
    setTimeout(resolve, ms);
  });
}

function setConversionProgress(snapshot, isError = false) {
  const progress = Math.max(0, Math.min(100, snapshot.progress || 0));
  conversionProgress.classList.remove("hidden");
  conversionProgress.classList.toggle("is-error", isError || snapshot.status === "failed");
  conversionProgressStage.textContent = snapshot.stage || "转换中";
  conversionProgressPercent.textContent = `${progress}%`;
  conversionProgressBar.style.width = `${progress}%`;
  conversionProgressMessage.textContent = snapshot.message || snapshot.error || "转换任务正在处理。";
}

function resetConversionProgress() {
  setConversionProgress({
    status: "queued",
    progress: 0,
    stage: "等待转换",
    message: "转换任务已准备启动。",
  });
}

function detectChapters(text) {
  return window.StoryChapters.detectChapters(text);
}

function updateChapterCount() {
  const chapters = detectChapters(novelInput.value);
  document.querySelector("#chapterCount").textContent = `已识别 ${chapters.length} 个章节`;
  if (currentNovelView === "chapter") {
    renderChapterView();
  }
}

function renderChapterView() {
  chapterView.innerHTML = "";
  const chapters = detectChapters(novelInput.value);
  if (chapters.length === 0) {
    chapterView.appendChild(
      createElement("p", "chapter-empty", "请填写正文；没有章节标题也可以转换，只有空标题时请补充内容。"),
    );
    return;
  }
  chapters.forEach((chapter, index) => {
    const item = createElement("details", "chapter-item");
    if (index === 0) {
      item.open = true;
    }
    item.appendChild(
      createElement("summary", "chapter-title", `${chapter.title}（${chapter.content.length} 字）`),
    );
    item.appendChild(createElement("div", "chapter-text", chapter.content));
    chapterView.appendChild(item);
  });
}

function setNovelView(view) {
  currentNovelView = view;
  novelEditViewButton.classList.toggle("is-active", view === "edit");
  novelChapterViewButton.classList.toggle("is-active", view === "chapter");
  novelInput.classList.toggle("hidden", view !== "edit");
  chapterView.classList.toggle("hidden", view !== "chapter");
  if (view === "chapter") {
    renderChapterView();
  }
}

function errorMessage(data, fallback) {
  if (typeof data.detail === "string") return data.detail;
  const message = data.detail?.[0]?.msg;
  return typeof message === "string" ? message.replace(/^Value error, /, "") : fallback;
}

function fileExtension(fileName) {
  const dotIndex = fileName.lastIndexOf(".");
  return dotIndex >= 0 ? fileName.slice(dotIndex).toLowerCase() : "";
}

function fileTitle(fileName) {
  const dotIndex = fileName.lastIndexOf(".");
  return dotIndex > 0 ? fileName.slice(0, dotIndex) : fileName;
}

function isSupportedTextNovelFile(file) {
  if (file.type.startsWith("text/")) {
    return true;
  }
  return supportedTextNovelFileExtensions.includes(fileExtension(file.name));
}

function isEpubNovelFile(file) {
  return fileExtension(file.name) === ".epub";
}

function isUnsupportedEbookFile(file) {
  return unsupportedEbookFileExtensions.includes(fileExtension(file.name));
}

function decodeNovelFileContent(buffer) {
  try {
    return new TextDecoder("utf-8", { fatal: true }).decode(buffer);
  } catch {
    return new TextDecoder("gb18030").decode(buffer);
  }
}

function readFileAsArrayBuffer(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.addEventListener("load", () => {
      if (reader.result instanceof ArrayBuffer) {
        resolve(reader.result);
        return;
      }
      reject(new Error("文件读取失败"));
    });
    reader.addEventListener("error", () => {
      reject(new Error("文件读取失败，请确认文件未被占用或损坏。"));
    });
    reader.readAsArrayBuffer(file);
  });
}

function arrayBufferToBase64(buffer) {
  const bytes = new Uint8Array(buffer);
  const chunkSize = 0x8000;
  let binary = "";
  for (let index = 0; index < bytes.length; index += chunkSize) {
    const chunk = bytes.subarray(index, index + chunkSize);
    binary += String.fromCharCode(...chunk);
  }
  return btoa(binary);
}

function createProfileRow(label, value) {
  const row = document.createElement("tr");
  const heading = document.createElement("th");
  const cell = document.createElement("td");

  heading.textContent = label;
  cell.textContent = value;
  row.append(heading, cell);

  return row;
}

function createElement(tag, className, text) {
  const node = document.createElement(tag);
  if (className) {
    node.className = className;
  }
  if (text !== undefined && text !== null && text !== "") {
    node.textContent = text;
  }
  return node;
}

function characterNameMap(screenplay) {
  const map = new Map();
  (screenplay.characters || []).forEach((character) => {
    map.set(character.id, character.name || character.id);
  });
  return map;
}

function dialogueCue(element, names) {
  const speaker = names.get(element.character) || element.character || "未署名";
  const notes = [element.parenthetical, element.emotion].filter((item) => item && item.trim());
  return notes.length ? `${speaker}（${notes.join(" · ")}）` : speaker;
}

function renderSceneMeta(scene) {
  const meta = createElement("div", "scene-beats");
  [
    ["目标", scene.goal],
    ["冲突", scene.conflict],
    ["节拍", scene.beat],
    ["潜台词", scene.subtext],
  ].forEach(([label, value]) => {
    if (!value) {
      return;
    }
    const row = createElement("div", "scene-beat");
    row.append(createElement("span", "beat-label", label), createElement("span", "beat-text", value));
    meta.appendChild(row);
  });
  return meta;
}

function renderChips(label, values) {
  if (!values || values.length === 0) {
    return null;
  }
  const wrap = createElement("div", "scene-chips");
  wrap.appendChild(createElement("span", "chips-label", label));
  values.forEach((value) => wrap.appendChild(createElement("span", "chip", value)));
  return wrap;
}

function renderSceneBody(scene, names) {
  const body = createElement("div", "scene-body");
  (scene.elements || []).forEach((element) => {
    if (element.type === "dialogue") {
      const block = createElement("div", "line-dialogue");
      block.append(
        createElement("span", "cue", dialogueCue(element, names)),
        createElement("p", "dlg", element.text),
      );
      body.appendChild(block);
      return;
    }
    body.appendChild(createElement("p", "line-action", element.text));
  });
  return body;
}

function renderDecisions(scene) {
  const decisions = scene.dramatization_decisions || [];
  if (decisions.length === 0) {
    return null;
  }
  const details = createElement("details", "scene-decisions");
  details.appendChild(createElement("summary", null, `叙述 → 戏剧化决策（${decisions.length}）`));
  decisions.forEach((decision) => {
    const row = createElement("div", "decision-row");
    row.appendChild(createElement("span", `decision-target target-${decision.target}`, decision.target));
    const detail = createElement("div", "decision-detail");
    detail.appendChild(createElement("p", "decision-source", decision.source_text));
    if (decision.rendering && decision.rendering !== decision.source_text) {
      detail.appendChild(createElement("p", "decision-rendering", `→ ${decision.rendering}`));
    }
    // 只展示“原文 → 改写方向”的分类分析，不再展示方法论式的 reason 说明文字。
    row.appendChild(detail);
    details.appendChild(row);
  });
  return details;
}

// 与后端 scene_review.CRITERIA_LABELS 保持一致：此前这里是三个简称，
// 和报告里的字段名对不上，用户核对分数时会困惑。
const CRITERIA_LABELS = {
  dramatization: "戏剧化程度",
  dialogue_conflict: "对白推动冲突",
  residual_narration: "残留旁白",
  character_voice: "人物语气一致性",
};

const OPERATION_LABELS = {
  rewrite_dialogue: "重新生成本场对白",
  strengthen_conflict: "加强戏剧冲突",
  short_drama_pace: "改成短剧节奏",
  add_camera_hints: "增加镜头提示",
  reduce_narration: "减少旁白",
  adjust_character_voice: "调整人物语气",
};

function emptyReviewReport() {
  return {
    version: "1",
    screenplay_title: latestScreenplay ? latestScreenplay.title : "",
    mode: reviewModeInput.value,
    threshold: Number(reviewThresholdInput.value) || 7,
    rounds_used: 0,
    machine: {},
    human: {},
    summary: {},
  };
}

function ensureReviewReport() {
  if (!latestReviewReport) {
    latestReviewReport = emptyReviewReport();
  }
  return latestReviewReport;
}

function renderReviewBadge(sceneId) {
  const result = latestReviewReport && latestReviewReport.machine[sceneId];
  if (!result) {
    return null;
  }
  const passed = result.verdict === "pass";
  const badge = createElement(
    "span",
    `review-badge ${passed ? "review-pass" : "review-fail"}`,
    `机审 ${result.total} 分 · ${passed ? "通过" : "未通过"}`,
  );
  const details = Object.entries(result.scores || {})
    .map(([key, value]) => `${CRITERIA_LABELS[key] || key}：${value}`)
    .join("\n");
  const issues = (result.issues || []).join("\n");
  badge.title = issues ? `${details}\n问题：\n${issues}` : details;
  return badge;
}

// 原生 title 提示触屏和键盘都不可达，评分明细另给一个可展开区域：四项得分、
// 判定依据（均分 vs 阈值）、问题清单与建议操作都摊开，用户不必猜分数怎么来的。
function renderReviewDetail(sceneId) {
  const result = latestReviewReport && latestReviewReport.machine[sceneId];
  if (!result) {
    return null;
  }
  const passed = result.verdict === "pass";
  const threshold = latestReviewReport.threshold ?? 7;
  const wrap = createElement("details", "review-detail");
  wrap.appendChild(
    createElement("summary", "review-detail-summary", `评分明细（均分 ${result.total}）`),
  );

  const grid = createElement("div", "review-detail-grid");
  Object.entries(result.scores || {}).forEach(([key, value]) => {
    const item = createElement("span", "review-detail-item");
    item.append(
      createElement("span", "review-detail-label", CRITERIA_LABELS[key] || key),
      createElement("strong", "review-detail-score", String(value)),
    );
    grid.appendChild(item);
  });
  wrap.appendChild(grid);

  wrap.appendChild(
    createElement(
      "p",
      "review-detail-rule",
      `判定：四项等权平均 ${result.total} ${passed ? "≥" : "<"} 达标线 ${threshold} → ${
        passed ? "通过" : "未通过"
      }。`,
    ),
  );

  if ((result.issues || []).length) {
    const list = createElement("ul", "review-detail-issues");
    result.issues.forEach((issue) => {
      list.appendChild(createElement("li", "", issue));
    });
    wrap.appendChild(list);
  }

  if (result.suggested_operation) {
    const operation = OPERATION_LABELS[result.suggested_operation] || result.suggested_operation;
    // 通过的场景也带建议操作，它指向四项里最弱的一环，措辞上区分开避免误解。
    wrap.appendChild(
      createElement(
        "p",
        "review-detail-operation",
        `${passed ? "可选优化方向" : "建议修正操作"}：${operation}`,
      ),
    );
  }
  return wrap;
}

function renderHumanReviewControls(sceneId) {
  const wrap = createElement("div", "human-review");
  const verdict = (latestReviewReport && latestReviewReport.human[sceneId]) || null;

  const label = createElement("span", "human-review-label", "人审");
  const approveButton = createElement(
    "button",
    `ghost-button review-approve${verdict && verdict.status === "approved" ? " is-active" : ""}`,
    verdict && verdict.status === "approved" ? "已通过" : "通过",
  );
  approveButton.type = "button";
  const rejectButton = createElement(
    "button",
    `ghost-button review-reject${verdict && verdict.status === "rejected" ? " is-active" : ""}`,
    verdict && verdict.status === "rejected" ? "已驳回" : "驳回",
  );
  rejectButton.type = "button";
  const commentInput = document.createElement("input");
  commentInput.className = "human-review-comment";
  commentInput.placeholder = "审阅意见（可选）";
  commentInput.value = verdict ? verdict.comment : "";

  const record = (status) => {
    const report = ensureReviewReport();
    report.human[sceneId] = {
      scene_id: sceneId,
      status,
      comment: commentInput.value.trim(),
      reviewed_at: new Date().toISOString(),
    };
    renderScreenplay(latestScreenplay);
    setMessage(`已记录 ${sceneId} 的人审结论：${status === "approved" ? "通过" : "驳回"}。`);
  };
  approveButton.addEventListener("click", () => record("approved"));
  rejectButton.addEventListener("click", () => record("rejected"));
  commentInput.addEventListener("change", () => {
    if (latestReviewReport && latestReviewReport.human[sceneId]) {
      latestReviewReport.human[sceneId].comment = commentInput.value.trim();
    }
  });

  wrap.append(label, approveButton, rejectButton, commentInput);
  return wrap;
}

async function runMachineReview() {
  if (!yamlOutput.value) {
    setMessage("请先生成或输入 YAML 剧本。", true);
    return;
  }

  runReviewButton.disabled = true;
  const modeName = reviewModeInput.value === "ai" ? "AI" : "本地";
  setMessage(`正在使用${modeName}模式机审场景……`);

  try {
    const response = await fetch("/api/scenes/review", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        yaml_text: yamlOutput.value,
        mode: reviewModeInput.value,
        auto_fix: reviewAutoFixInput.checked,
        threshold: Number(reviewThresholdInput.value) || null,
      }),
    });
    const data = await response.json();

    if (!response.ok) {
      throw new Error(errorMessage(data, "机审失败"));
    }

    const previousHuman = latestReviewReport ? latestReviewReport.human : {};
    latestReviewReport = data.report;
    latestReviewReport.human = { ...previousHuman, ...latestReviewReport.human };
    if (data.screenplay && data.yaml_text) {
      showScreenplay(data.screenplay, data.yaml_text);
    } else {
      renderScreenplay(latestScreenplay);
    }
    setMessage(data.message);
  } catch (error) {
    setMessage(error.message, true);
  } finally {
    runReviewButton.disabled = false;
  }
}

function downloadReviewReport() {
  if (!latestReviewReport) {
    setMessage("请先执行机审或记录人审结论。", true);
    return;
  }

  const blob = new Blob([JSON.stringify(latestReviewReport, null, 2)], {
    type: "application/json;charset=utf-8",
  });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = "review-report.json";
  link.click();
  URL.revokeObjectURL(link.href);
}

function renderScene(scene, index, names) {
  const article = createElement("article", "scene");
  article.dataset.sceneId = scene.id;

  const slug = createElement("div", "scene-slug");
  const number = createElement("button", "scene-no", `SCENE ${index + 1}`);
  number.type = "button";
  number.title = "点击把此场景设为对话改写的当前场景";
  number.addEventListener("click", () => {
    setCurrentScene(scene.id);
    setMessage(`已选择 ${scene.id}，接下来的改写要求默认作用在这一场。`);
  });
  slug.append(
    number,
    createElement("span", "slug-line", scene.heading),
    createElement("span", "scene-source", scene.source_chapter),
  );
  const reviewBadge = renderReviewBadge(scene.id);
  if (reviewBadge) {
    slug.appendChild(reviewBadge);
  }
  article.appendChild(slug);

  if (scene.summary) {
    article.appendChild(createElement("p", "scene-summary", scene.summary));
  }
  article.appendChild(renderSceneMeta(scene));

  const presentNames = (scene.characters_present || []).map((id) => names.get(id) || id);
  const present = renderChips("出场", presentNames);
  if (present) {
    article.appendChild(present);
  }
  const props = renderChips("道具", scene.props || []);
  if (props) {
    article.appendChild(props);
  }

  article.appendChild(renderSceneBody(scene, names));

  if (scene.camera_hints && scene.camera_hints.length) {
    const camera = createElement("div", "scene-camera");
    camera.appendChild(createElement("span", "camera-label", "镜头"));
    scene.camera_hints.forEach((hint) => camera.appendChild(createElement("p", "camera-hint", hint)));
    article.appendChild(camera);
  }

  const decisions = renderDecisions(scene);
  if (decisions) {
    article.appendChild(decisions);
  }
  const reviewDetail = renderReviewDetail(scene.id);
  if (reviewDetail) {
    article.appendChild(reviewDetail);
  }
  article.appendChild(renderHumanReviewControls(scene.id));
  if (window.Studio && latestScreenplay) window.Studio.addInlineEditor(article, scene.id);
  return article;
}

// 表头与场景列表拆开：流式转换要能先画表头、再逐场追加，而原来的实现开头就
// innerHTML = "" 全量重绘，追加一场就得把已显示的全部重画一遍。
function renderScreenplayHeader(meta, sceneCount) {
  scriptPreview.innerHTML = "";
  const header = createElement("header", "script-meta");
  header.appendChild(createElement("h3", "script-title", meta.title));
  if (meta.logline) {
    header.appendChild(createElement("p", "script-logline", meta.logline));
  }
  const tags = createElement("div", "script-tags");
  if (meta.genre) {
    tags.appendChild(createElement("span", "tag", meta.genre));
  }
  if (meta.adaptation_type) {
    tags.appendChild(createElement("span", "tag tag-accent", meta.adaptation_type));
  }
  // 场景数在流式过程中一直增长：留住这个节点的引用，逐场就地更新。
  sceneCountTag = createElement("span", "tag", `${sceneCount} 场`);
  tags.appendChild(sceneCountTag);
  header.appendChild(tags);
  const brief = meta.creative_brief;
  if (brief && ["auto", "goal"].includes(brief.template_id)) {
    const details = createElement("details", "creative-summary");
    const planned = brief.template_id === "auto";
    const pace = { fast: "紧凑", balanced: "适中", slow: "舒缓" };
    const fidelity = { strict: "忠实原著", balanced: "适度改写", creative: "表达扩展" };
    const summary = planned
      ? "创作方案 · " + pace[brief.pacing] + " · " + fidelity[brief.fidelity]
      : "已记录的创作目标";
    details.appendChild(createElement("summary", "", summary));
    if (planned) details.appendChild(createElement("p", "", brief.name + " · " + brief.tone));
    if (brief.instructions) details.appendChild(createElement("p", "", brief.instructions));
    header.appendChild(details);
  }
  scriptPreview.appendChild(header);
}

function renderScreenplay(screenplay) {
  scriptPreview.innerHTML = "";
  if (!screenplay) {
    return;
  }
  const names = characterNameMap(screenplay);
  const scenes = screenplay.scenes || [];
  renderScreenplayHeader(screenplay, scenes.length);

  scenes.forEach((scene, index) => {
    scriptPreview.appendChild(renderScene(scene, index, names));
  });
}

// ------------------------------------------------------------------ 流式渲染

function resetSceneStream() {
  streamedSceneCount = 0;
  streamedNames = new Map();
  sceneCountTag = null;
  hasStreamedContent = false;
}

function beginSceneStream(meta) {
  streamedNames = new Map();
  (meta.characters || []).forEach((character) => {
    streamedNames.set(character.id, character.name || character.id);
  });
  streamedSceneCount = 0;
  renderScreenplayHeader(meta, 0);
  // 流式是预览侧的能力：此刻 yaml_text 还没到，停在"源码"视图只会看到空文本域。
  setScriptView("preview");
}

function appendStreamedScene(scene) {
  if (!sceneCountTag) {
    // 没收到 meta 就先来了场景（理论上不会发生）：补一个最小表头，不丢内容。
    beginSceneStream({ title: titleInput.value || "未命名改编", characters: [] });
  }
  scriptPreview.appendChild(renderScene(scene, streamedSceneCount, streamedNames));
  streamedSceneCount += 1;
  sceneCountTag.textContent = `${streamedSceneCount} 场`;
  hasStreamedContent = true;
  setScriptView(currentScriptView);
}

function setScriptView(view) {
  currentScriptView = view;
  previewViewButton.classList.toggle("is-active", view === "preview");
  sourceViewButton.classList.toggle("is-active", view === "source");

  // 门禁放宽：yaml_text 只在转换完成时才有，而流式场景在那之前就该可见。
  // 仍以 yamlOutput.value 为准会把已流出的场景渲染进隐藏面板。
  if (!yamlOutput.value && !hasStreamedContent && view !== "source") {
    emptyState.classList.remove("hidden");
    scriptPreview.classList.add("hidden");
    yamlOutput.classList.toggle("hidden", view !== "source");
    return;
  }

  emptyState.classList.add("hidden");
  // 流式过程中源码还是空的：即使停在"源码"视图也先显示预览，否则用户对着
  // 空文本域，看不到正在生成的内容。
  const showPreview = view !== "source" || (!yamlOutput.value && hasStreamedContent);
  scriptPreview.classList.toggle("hidden", !showPreview);
  yamlOutput.classList.toggle("hidden", showPreview);
}

// 角色不再由下拉框选择：用户在对话里直接写名字，服务端按 name 精确匹配回 id
// （匹配不上就交给重写层自动挑人），所以前端不必再维护一份角色清单。
function setCurrentScene(sceneId) {
  currentSceneId = sceneId;
  if (chatSceneChip) {
    chatSceneChip.textContent = `当前场景：${sceneId}`;
  }
  window.Studio?.selectScene(sceneId);
}

function showScreenplay(screenplay, yamlText) {
  latestScreenplay = screenplay;
  preparePlotSimulation(screenplay);
  yamlOutput.value = yamlText;
  renderScreenplay(screenplay);
  const scenes = screenplay.scenes || [];
  // 剧本换了以后旧的 currentSceneId 可能已不存在，回落到第一场。
  if (scenes.length && !scenes.some((scene) => scene.id === currentSceneId)) {
    setCurrentScene(scenes[0].id);
  }
  setScriptView(currentScriptView);
  updateScreenplayStatus();
  window.Studio?.onScriptChanged(screenplay, yamlText);
}

// 「智能改编」视图里看不到剧本面板，用一行摘要说明当前拿什么在跑，
// 免得代理跑完了却不知道结果去哪看。
function updateScreenplayStatus() {
  if (!screenplayStatusText) {
    return;
  }
  if (!latestScreenplay || !yamlOutput.value) {
    screenplayStatusText.textContent =
      "还没有剧本：请先在「工作台」生成，或粘贴 YAML 后校验。";
    return;
  }
  const sceneCount = (latestScreenplay.scenes || []).length;
  const summary = latestReviewReport && latestReviewReport.summary;
  const scorePart =
    summary && summary.avg_score !== undefined
      ? `，机审均分 ${summary.avg_score}（${summary.pass_count || 0} 通过 / ${
          summary.fail_count || 0
        } 未通过）`
      : "，尚未机审";
  screenplayStatusText.textContent = `当前剧本《${latestScreenplay.title}》：${sceneCount} 个场景${scorePart}。`;
}

function setActiveView(view) {
  const group = { profiles: "knowledge", graph: "knowledge", studio: "workbench",
    jobs: "providers", metrics: "providers" }[view] || view;
  document.querySelectorAll("[data-home]").forEach((button) => {
    button.classList.toggle("is-active", button.dataset.home === group);
    button.setAttribute("aria-pressed", String(button.dataset.home === group));
  });
  document.querySelectorAll("[data-group]").forEach((nav) => {
    nav.classList.toggle("hidden", nav.dataset.group !== group);
  });
  const graph = view === "graph";
  document.getElementById("studioTitle").textContent = graph ? "剧情图谱与时间线" : "编辑与导出";
  document.getElementById("studioTabs").classList.toggle("hidden", graph);
  document.getElementById("viewGraphButton").classList.toggle("is-active", graph);
  document.getElementById("studioJobs").classList.toggle("hidden", graph);
  document.querySelectorAll("[data-graph-filter]").forEach((label) => {
    label.hidden = !graph;
  });
  if (view === "metrics") refreshMetrics();
  if (view === "jobs") refreshJobHistory();
  const views = {
    workbench: [viewWorkbenchButton, viewWorkbench],
    profiles: [viewProfilesButton, viewProfiles],
    studio: [document.querySelector("#viewStudioButton"), document.querySelector("#viewStudio")],
    knowledge: [document.querySelector("#viewKnowledgeButton"), document.querySelector("#viewKnowledge")],
    agents: [null, viewAgents],
    providers: [viewProvidersButton, viewProviders],
    metrics: [viewMetricsButton, viewMetrics],
    jobs: [document.getElementById("viewJobsButton"), document.getElementById("viewJobs")],
  };
  Object.entries(views).forEach(([name, [button, panel]]) => {
    if (button) {
      button.classList.toggle("is-active", name === view);
    }
    if (panel) {
      panel.classList.toggle("hidden", name !== view && !(graph && name === "studio"));
    }
  });
  if (view === "agents") {
    updateScreenplayStatus();
  }
  if (view === "providers") {
    // 进来就拉一次：配置可能被别的标签页或直接编辑 .env 改过，
    // 让用户手动点刷新才看到真实状态没有意义。
    loadProviders();
  }
}

function renderProfiles(profiles) {
  profileGrid.innerHTML = "";
  profileEmptyState.classList.toggle("hidden", profiles.length > 0);

  profiles.forEach((profile) => {
    const card = document.createElement("article");
    const name = document.createElement("h3");
    const table = document.createElement("table");

    card.className = "profile-card";
    name.textContent = profile.name;
    table.append(
      createProfileRow("角色定位", profile.role),
      createProfileRow("性格", profile.personality),
      createProfileRow("目标", profile.goal),
      createProfileRow("与他人的关系", profile.relationships.join("；")),
      createProfileRow("出场章节", profile.appearance_chapters.join("、")),
      createProfileRow("关键变化", profile.key_change),
    );
    card.append(name, table);
    profileGrid.appendChild(card);
  });
}

async function loadExample() {
  setMessage("正在加载示例小说……");
  const response = await fetch("/api/examples/novel");
  const data = await response.json();

  if (!response.ok) {
    throw new Error(data.detail || "示例加载失败");
  }

  titleInput.value = data.title;
  genreInput.value = data.genre;
  adaptationTypeInput.value = "影视剧";
  convertModeInput.value = "demo";
  customFormInput.value = "";
  creativeGoalInput.value = "";
  updateCreativeSettings();
  novelInput.value = data.novel_text;
  updateChapterCount();
  setMessage("示例小说已填入。");
}

function applyImportedNovel(fileName, title, content) {
  novelInput.value = content;
  if (!titleInput.value.trim()) {
    titleInput.value = title || fileTitle(fileName);
  }
  updateChapterCount();
}

async function importTextNovelFile(file) {
  const buffer = await readFileAsArrayBuffer(file);
  applyImportedNovel(file.name, fileTitle(file.name), decodeNovelFileContent(buffer));
  setMessage(`已导入 ${file.name}。`);
}

async function importEpubNovelFile(file) {
  setMessage("正在解析 EPUB 文件……");
  const buffer = await readFileAsArrayBuffer(file);
  const response = await fetch("/api/novels/import", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      file_name: file.name,
      content_base64: arrayBufferToBase64(buffer),
    }),
  });
  const data = await response.json();

  if (!response.ok) {
    throw new Error(errorMessage(data, "EPUB 解析失败"));
  }

  applyImportedNovel(file.name, data.title, data.novel_text);
  setMessage(`已导入 ${data.file_name}，解析出 ${data.character_count} 个字符。`);
}

function importNovelFile(file) {
  if (!file) {
    return;
  }
  if (isUnsupportedEbookFile(file)) {
    setMessage("暂不支持直接解析 MOBI/AZW/AZW3，请先转换为 EPUB 或 TXT 后导入。", true);
    return;
  }
  if (!isSupportedTextNovelFile(file) && !isEpubNovelFile(file)) {
    setMessage("暂支持导入 EPUB、TXT、Markdown、CSV 和 LOG 等小说文件。", true);
    return;
  }

  const importTask = isEpubNovelFile(file) ? importEpubNovelFile(file) : importTextNovelFile(file);
  importTask.catch((error) => {
    setMessage(error.message, true);
  });
}

function updateCreativeSettings() {
  const custom = !adaptationTypeInput.value;
  document.querySelector("#customFormField").classList.toggle("hidden", !custom);
  customFormInput.disabled = !custom;
  customFormInput.required = custom;
  const local = convertModeInput.value === "demo";
  document.querySelector("#creativeHint").textContent = local
    ? "本地模式仅记录目标。切换到 AI 模式可自动规划写法和节奏。"
    : "自定义形式或填写目标时，Agent 会先为全剧规划写法和节奏，再分场生成。";
}

function conversionPayload() {
  return {
    title: titleInput.value,
    genre: genreInput.value,
    adaptation_type: adaptationTypeInput.value || customFormInput.value.trim(),
    mode: convertModeInput.value,
    novel_text: novelInput.value,
    enable_review: enableReviewInput.checked,
    creative_goal: creativeGoalInput.value.trim(),
  };
}

async function startConversionJob() {
  const response = await fetch("/api/convert/jobs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(conversionPayload()),
  });
  const data = await response.json();

  if (!response.ok) {
    throw new Error(errorMessage(data, "转换任务创建失败"));
  }
  setConversionProgress(data);
  return data.job_id;
}

async function fetchConversionJob(jobId) {
  const response = await fetch(`/api/convert/jobs/${jobId}`);
  const data = await response.json();

  if (!response.ok) {
    throw new Error(errorMessage(data, "转换进度查询失败"));
  }
  setConversionProgress(data);
  return data;
}

async function waitForConversionJob(jobId) {
  for (let attempt = 0; attempt < conversionMaxPolls; attempt += 1) {
    await sleep(conversionPollIntervalMs);
    const snapshot = await fetchConversionJob(jobId);
    if (snapshot.status === "succeeded" || snapshot.status === "failed") {
      return snapshot;
    }
  }

  throw new Error("转换任务等待超时，请稍后重试。");
}

function handleConversionEvent(event) {
  if (event.type === "meta") {
    beginSceneStream(event.meta || {});
    return false;
  }
  if (event.type === "scene") {
    if (event.scene) {
      appendStreamedScene(event.scene);
    }
    return false;
  }
  if (event.type === "progress") {
    setConversionProgress(event, event.status === "failed");
    return false;
  }
  // done：终态。结果本身不在事件里（可能是一整篇剧本），由 snapshot 取回。
  setConversionProgress(event, event.status === "failed");
  return true;
}

// 手写 SSE 解析而不用 EventSource：EventSource 无法设置请求头，而鉴权中间件
// 要求 Authorization: Bearer，用它就只能 401。
// 返回 true 表示流已读到终态；返回 false 表示这条通道不可用，调用方回退轮询。
async function streamConversionJob(jobId) {
  let response;
  try {
    response = await fetch(`/api/convert/jobs/${jobId}/events`, {
      headers: { Accept: "text/event-stream" },
    });
  } catch {
    return false;
  }
  if (!response.ok || !response.body || typeof response.body.getReader !== "function") {
    return false;
  }

  const reader = response.body.getReader();
  // stream: true 让跨 chunk 切断的多字节字符正确拼接——中文剧本必然踩到。
  const decoder = new TextDecoder("utf-8");
  let buffer = "";

  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) {
        // 流提前结束（代理断开等）而没有 done 事件：交给轮询收尾。
        return false;
      }
      buffer += decoder.decode(value, { stream: true });

      let separator = buffer.indexOf("\n\n");
      while (separator >= 0) {
        const frame = buffer.slice(0, separator);
        buffer = buffer.slice(separator + 2);
        separator = buffer.indexOf("\n\n");

        const payload = frame
          .split("\n")
          // 以 : 开头的是注释（保活），没有 data: 前缀的行一律忽略。
          .filter((line) => line.startsWith("data: "))
          .map((line) => line.slice(6))
          .join("\n");
        if (!payload) {
          continue;
        }

        let event;
        try {
          event = JSON.parse(payload);
        } catch {
          continue;
        }
        if (handleConversionEvent(event)) {
          return true;
        }
      }
    }
  } catch {
    // 读流中途出错：已显示的场景留着，剩下的交给轮询。
    return false;
  } finally {
    // 主动取消，让服务端的订阅者立刻被移除，不等超时。
    try {
      await reader.cancel();
    } catch {
      /* 已关闭 */
    }
  }
}

async function convertNovel() {
  if (!adaptationTypeInput.value && !customFormInput.value.trim()) {
    customFormInput.focus();
    setMessage("请填写自定义改编形式，或选择一种预设。", true);
    return;
  }
  convertButton.disabled = true;
  // 进度条和结果都在工作台，转换时切回来，避免在别的分区干等。
  setActiveView("workbench");
  const modeName = convertModeInput.value === "ai" ? "AI" : "本地";
  setMessage(`正在使用${modeName}模式生成 YAML 剧本……`);
  resetConversionProgress();
  // 上一轮流出来的场景不能留到这一轮：计数和名册都要归零。
  resetSceneStream();
  // 重新转换会重排 scene id，旧的审校报告随之失效。
  latestReviewReport = null;

  try {
    const jobId = await startConversionJob();
    // 先走 SSE 看剧本逐场长出来；这条通道不可用就退回 1Hz 轮询，
    // 转换本身不受影响（服务端不依赖有没有订阅者）。
    const streamedToEnd = await streamConversionJob(jobId);
    const snapshot = streamedToEnd
      ? await fetchConversionJob(jobId)
      : await waitForConversionJob(jobId);

    if (snapshot.status === "failed") {
      setConversionProgress(snapshot, true);
      throw new Error(snapshot.error || snapshot.message || "转换失败");
    }
    if (!snapshot.result) {
      throw new Error("转换任务完成但缺少结果。");
    }

    const data = snapshot.result;
    if (data.review_report) {
      latestReviewReport = data.review_report;
    }
    // 完成时必须整篇重渲染，不能沿用流式追加的 DOM：机审在转换之后运行且会
    // 改写场景内容，而 yaml_text / review_report / conversion_warnings 也都
    // 只在这一刻才到齐。
    const rewritten = streamedSceneCount > 0 && data.review_report;
    showScreenplay(data.screenplay, data.yaml_text);
    const securityWarnings = data.security_warnings || [];
    const conversionWarnings = data.conversion_warnings || [];
    setMessage(
      `已生成 ${data.screenplay.scenes.length} 个场景，改编形式：${data.adaptation_type}，当前模式：${data.mode}。` +
        (data.review_report
          ? `机审：${data.review_report.summary.pass_count || 0} 个通过，${
              data.review_report.summary.fail_count || 0
            } 个未通过。`
          : "") +
        (securityWarnings.length
          ? `安全提示：原文含 ${securityWarnings.length} 处疑似提示注入内容（已按数据处理，未影响转换）。`
          : "") +
        // 机审会改写已经流出来的场景：不说明的话，用户会以为自己看错了。
        (rewritten ? "（机审已修正部分场景，上方内容为最终版本。）" : "") +
        // 片段被跳过意味着剧本不完整，必须显式告知，否则用户只会觉得"效果不好"。
        (conversionWarnings.length ? ` ${conversionWarnings.join(" ")}` : ""),
      conversionWarnings.length > 0,
    );
  } catch (error) {
    setMessage(error.message, true);
    conversionProgress.classList.add("is-error");
  } finally {
    convertButton.disabled = false;
  }
}

async function analyzeCharacters() {
  // 触发按钮在「工作台」，结果渲染在「人物小传」视图：两处都要置灰，
  // 否则切过去还能再点一次，产生并发请求。
  const triggers = [analyzeCharactersButton, reanalyzeCharactersButton].filter(Boolean);

  if (!novelInput.value.trim()) {
    setMessage("请先在「工作台」粘贴或导入小说正文，再分析人物。", true);
    setActiveView("workbench");
    return;
  }

  triggers.forEach((button) => {
    button.disabled = true;
  });
  const modeName = convertModeInput.value === "ai" ? "AI" : "本地";
  setMessage(`正在使用${modeName}模式分析人物小传……`);

  try {
    const response = await fetch("/api/characters/profiles", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ novel_text: novelInput.value, mode: convertModeInput.value }),
    });
    const data = await response.json();

    if (!response.ok) {
      throw new Error(data.detail || "人物分析失败");
    }

    renderProfiles(data.profiles);
    // 结果不在当前视图里，照 convertNovel 的做法直接把用户带过去。
    setActiveView("profiles");
    setMessage(`已提取 ${data.profiles.length} 个人物小传，当前模式：${data.mode}。`);
  } catch (error) {
    setMessage(error.message, true);
  } finally {
    triggers.forEach((button) => {
      button.disabled = false;
    });
  }
}

async function validateYaml() {
  if (!yamlOutput.value) {
    setMessage("请先生成或输入 YAML 剧本。", true);
    return;
  }

  const sentYaml = yamlOutput.value;
  const response = await fetch("/api/yaml/validate", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ yaml_text: sentYaml, previous_yaml: window.Studio?.currentYaml() || "" }),
  });
  const data = await response.json();

  if (yamlOutput.value !== sentYaml) {
    setMessage("校验期间源码发生变化，已保留新编辑，请重新校验。", true);
    return;
  }

  if (!response.ok) {
    setMessage(data.detail || "YAML 校验失败", true);
    return;
  }

  if (data.screenplay) {
    latestReviewReport = null;
    showScreenplay(data.screenplay, data.yaml_text || yamlOutput.value);
  }
  setMessage(data.message);
}

function renderChatMessages() {
  // 全量重渲染：对话条数是人工输入量级，简单胜过增量维护。
  chatLog.innerHTML = "";
  chatLog.classList.toggle("hidden", chatMessages.length === 0);

  chatMessages.forEach((turn) => {
    const item = createElement(
      "div",
      turn.role === "user" ? "chat-message chat-message-user" : "chat-message",
    );
    item.appendChild(
      createElement("span", "chat-message-role", turn.role === "user" ? "你" : "改写助手"),
    );
    item.appendChild(createElement("p", "chat-message-body", turn.content));
    if (turn.operation) {
      // 让用户看清模型把这句话理解成了哪个操作，误解时能立刻换个说法。
      item.appendChild(
        createElement(
          "span",
          "chat-message-op",
          `${OPERATION_LABELS[turn.operation] || turn.operation}（${turn.sceneId || ""}）`,
        ),
      );
    }
    chatLog.appendChild(item);
  });

  chatLog.scrollTop = chatLog.scrollHeight;
}

function appendChatMessage(role, content, extra = {}) {
  chatMessages.push({ role, content, ...extra });
  renderChatMessages();
}

function updateChatModeHint() {
  if (!chatModeHint) {
    return;
  }
  chatModeHint.textContent =
    chatModeInput.value === "ai"
      ? "AI 模式：你的原话会作为改写要求一起交给模型，语气、指名角色这类细节都会生效。"
      : "本地模式按关键词识别操作（对白 / 冲突 / 节奏 / 镜头 / 旁白 / 语气），不会理解原话里的细微差别；切到 AI 模式后，你的原话会作为改写要求一起交给模型。";
}

async function sendChatMessage() {
  const text = chatInput.value.trim();
  if (!text) {
    setMessage("请先输入改写要求。", true);
    return;
  }
  if (!yamlOutput.value) {
    setMessage("请先生成或输入 YAML 剧本。", true);
    return;
  }

  // 历史只回传本轮之前的对话：本轮消息由 message 字段单独携带。
  const history = chatMessages.map((turn) => ({ role: turn.role, content: turn.content }));
  appendChatMessage("user", text);
  chatInput.value = "";
  chatSendButton.disabled = true;
  setMessage("正在理解改写要求……");

  try {
    const response = await fetch("/api/scenes/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        yaml_text: yamlOutput.value,
        message: text,
        history,
        mode: chatModeInput.value,
        scene_id: currentSceneId,
      }),
    });
    const data = await response.json();

    if (!response.ok) {
      throw new Error(errorMessage(data, "对话改写失败"));
    }

    appendChatMessage("assistant", data.reply, {
      operation: data.operation || "",
      sceneId: data.scene_id || "",
    });

    if (data.refusal) {
      // 只回话不改剧本：例如"改到白天"这类局部重写改不了的字段。
      setMessage(data.refusal, true);
      return;
    }

    showScreenplay(data.screenplay, data.yaml_text);
    setCurrentScene(data.scene_id);
    setMessage(`已按你的要求更新 ${data.scene_id}，模式：${data.mode}。`);
  } catch (error) {
    appendChatMessage("assistant", error.message);
    setMessage(error.message, true);
  } finally {
    chatSendButton.disabled = false;
  }
}

function downloadYaml() {
  if (!yamlOutput.value) {
    setMessage("请先生成 YAML 剧本。", true);
    return;
  }

  const blob = new Blob([yamlOutput.value], { type: "text/yaml;charset=utf-8" });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = "screenplay.yaml";
  link.click();
  URL.revokeObjectURL(link.href);
}

async function askStoryQuestion(event) {
  event.preventDefault();
  const button = document.querySelector("#askStoryButton");
  const answer = document.querySelector("#storyAnswer");
  const evidence = document.querySelector("#storyEvidence");
  if (!novelInput.value.trim()) {
    answer.textContent = "请先在工作台粘贴或导入小说。";
    return;
  }
  button.disabled = true;
  evidence.replaceChildren();
  answer.textContent = "正在查找原文依据…";
  try {
    const range = document.querySelector("#storyBeforeChapter").value;
    const response = await fetch("/api/rag/answer", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        novel_text: novelInput.value,
        query: document.querySelector("#storyQuestion").value,
        mode: document.querySelector("#storyAnswerMode").value,
        before_chapter: range ? Number(range) : null,
        rerank: document.querySelector("#storyRerank").checked,
      }),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "请检查问题和章节范围。");
    const storage = data.stats?.storage;
    document.querySelector("#storyIndexStatus").textContent = storage?.persistent
      ? `持久化索引 ${storage.index_id.slice(0, 12)} · ${storage.backend} · ${storage.dimension} 维 · ${storage.reused ? "复用已保存索引" : `已保存，本次新嵌入 ${storage.embedded_documents} 个片段`}。`
      : `本次使用 ${data.retriever} 检索；${data.stats?.warnings?.length ? data.stats.warnings.join("；") : "未使用持久化向量索引"}。`;
    answer.textContent = [data.answer, ...data.warnings].join("\n");
    const citations = data.citations.length ? data.citations : data.hits.map((hit) => ({
      chapter: hit.chapter, doc_id: hit.doc_id, quote: hit.snippet,
    }));
    citations.forEach((citation) => {
      const card = document.createElement("article");
      const heading = document.createElement("h3");
      const quote = document.createElement("blockquote");
      heading.textContent = citation.chapter;
      quote.textContent = citation.quote;
      card.append(heading, quote);
      evidence.append(card);
    });
  } catch (error) {
    answer.textContent = error.message;
  } finally {
    button.disabled = false;
  }
}

document.querySelector("#storyQuestionForm").addEventListener("submit", askStoryQuestion);
document.querySelector("#ragBuildIndex").addEventListener("click", async () => {
  const button = document.querySelector("#ragBuildIndex"), message = document.querySelector("#ragIndexMessage");
  if (!novelInput.value.trim()) { message.textContent = "请先在工作台导入正文。"; return; }
  button.disabled = true; message.textContent = "正在构建或读取向量索引……";
  try {
    const response = await fetch("/api/rag/indexes", {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({novel_text:novelInput.value})});
    const data = await response.json(); if (!response.ok) throw new Error(errorMessage(data,"索引构建失败"));
    message.textContent = `${data.storage.reused ? "已复用" : "已保存"}索引 ${data.storage.index_id.slice(0,12)}，${data.doc_count} 个片段，${data.storage.dimension} 维。`;
    await listRagIndexes();
  } catch(error) { message.textContent=error.message; } finally {button.disabled=false;}
});
async function listRagIndexes() {
  const box=document.querySelector("#ragIndexList");
  const response=await fetch("/api/rag/indexes"),data=await response.json();
  if(!response.ok)throw new Error(errorMessage(data,"索引列表读取失败"));
  box.replaceChildren();
  if(!data.indexes.length)box.append(createElement("p","","当前命名空间没有已保存的向量索引。"));
  for(const item of data.indexes){
    const row=createElement("article","plot-scene");
    row.append(createElement("p","",`${item.index_id.slice(0,12)} · ${item.model_name}（版本 ${item.model_revision}）· ${item.doc_count} 片段 · ${item.dimension} 维`));
    row.append(createElement("p","scene-chat-hint",`原文指纹 ${item.source_hash.slice(0,12)} · ${new Date(item.created_at).toLocaleString()}`));
    const button=createElement("button","ghost-button","删除此索引");button.type="button";
    button.onclick=async()=>{if(!window.confirm("删除这份向量索引及不再共享的向量？之后可重新构建，原小说和剧本不受影响。"))return;
      try{const removed=await fetch(`/api/rag/indexes/${item.index_id}`,{method:"DELETE"});const result=await removed.json();if(!removed.ok)throw new Error(errorMessage(result,"删除失败"));document.querySelector("#ragIndexMessage").textContent=result.message;await listRagIndexes();}
      catch(error){document.querySelector("#ragIndexMessage").textContent=error.message;}};
    row.append(button);box.append(row);
  }
}
document.querySelector("#ragListIndexes").addEventListener("click",()=>listRagIndexes().catch(error=>{document.querySelector("#ragIndexMessage").textContent=error.message;}));
document.querySelector("#viewKnowledgeButton").addEventListener("click", () => setActiveView("knowledge"));
document.querySelector("#storyAnswerMode").addEventListener("change", (event) => {
  const rerank = document.querySelector("#storyRerank");
  rerank.disabled = event.target.value !== "ai";
  if (rerank.disabled) rerank.checked = false;
});

document.querySelector("#loadExampleButton").addEventListener("click", () => {
  loadExample().catch((error) => setMessage(error.message, true));
});
importNovelFileButton.addEventListener("click", () => {
  novelFileInput.click();
});
novelFileInput.addEventListener("change", () => {
  importNovelFile(novelFileInput.files[0]);
  novelFileInput.value = "";
});
adaptationTypeInput.addEventListener("change", () => {
  updateCreativeSettings();
  if (!adaptationTypeInput.value) customFormInput.focus();
});
convertModeInput.addEventListener("change", updateCreativeSettings);
updateCreativeSettings();
document.querySelector("#convertButton").addEventListener("click", convertNovel);
document.querySelector("#analyzeCharactersButton").addEventListener("click", analyzeCharacters);
reanalyzeCharactersButton.addEventListener("click", analyzeCharacters);
document.querySelector("#validateButton").addEventListener("click", validateYaml);
document.querySelector("#downloadButton").addEventListener("click", downloadYaml);
previewViewButton.addEventListener("click", () => setScriptView("preview"));
sourceViewButton.addEventListener("click", () => setScriptView("source"));
novelEditViewButton.addEventListener("click", () => setNovelView("edit"));
novelChapterViewButton.addEventListener("click", () => setNovelView("chapter"));
chatSendButton.addEventListener("click", sendChatMessage);
chatInput.addEventListener("keydown", (event) => {
  // Enter 发送、Shift+Enter 换行：多行改写要求仍可手动折行。
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    sendChatMessage();
  }
});
chatModeInput.addEventListener("change", updateChatModeHint);
runReviewButton.addEventListener("click", runMachineReview);
downloadReviewReportButton.addEventListener("click", downloadReviewReport);
document.querySelectorAll("[data-home]").forEach((button) => {
  button.addEventListener("click", () => setActiveView(button.dataset.home));
});
document.getElementById("viewJobsButton").addEventListener("click", () => setActiveView("jobs"));
viewWorkbenchButton.addEventListener("click", () => setActiveView("workbench"));
viewProfilesButton.addEventListener("click", () => setActiveView("profiles"));
viewProvidersButton.addEventListener("click", () => setActiveView("providers"));
viewMetricsButton.addEventListener("click", () => setActiveView("metrics"));
backToWorkbenchButton.addEventListener("click", () => setActiveView("workbench"));
novelInput.addEventListener("input", updateChapterCount);
