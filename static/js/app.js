/* ========= AI 作业批改平台 主逻辑 ========= */
const $ = (id) => document.getElementById(id);
let currentImage = null; // {image_name, image_url}

function escapeHtml(s) {
  if (s === null || s === undefined) return "";
  return String(s)
    .replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

/* 图片地址附加登录态：<img> 无法携带 Authorization 头，服务端 /uploads 支持 ?token= 校验 */
function imgUrl(url) {
  if (!url) return "";
  const sep = url.includes("?") ? "&" : "?";
  return url + sep + "token=" + encodeURIComponent(localStorage.getItem("token") || "");
}

function toast(msg, type = "") {
  const el = $("toast");
  el.textContent = msg;
  el.className = "show " + type;
  setTimeout(() => (el.className = ""), 2800);
}

/* 内联 SVG 图标（与页面设计系统保持一致，stroke 风格） */
const _svg = (inner) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">${inner}</svg>`;
const ICON = {
  target: _svg('<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="5"/><circle cx="12" cy="12" r="1.2" fill="currentColor"/>'),
  file: _svg('<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="13" y2="17"/>'),
  database: _svg('<ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5v14c0 1.66 4 3 9 3s9-1.34 9-3V5"/><path d="M3 12c0 1.66 4 3 9 3s9-1.34 9-3"/>'),
  layers: _svg('<polygon points="12 2 2 7 12 12 22 7 12 2"/><polyline points="2 17 12 22 22 17"/><polyline points="2 12 12 17 22 12"/>'),
  plug: _svg('<path d="M9 2v6"/><path d="M15 2v6"/><path d="M6 8h12v4a6 6 0 0 1-12 0z"/><path d="M12 18v4"/>'),
  cpu: _svg('<rect x="5" y="5" width="14" height="14" rx="2"/><rect x="9" y="9" width="6" height="6" rx="1"/><path d="M9 2v3"/><path d="M15 2v3"/><path d="M9 19v3"/><path d="M15 19v3"/><path d="M2 9h3"/><path d="M2 15h3"/><path d="M19 9h3"/><path d="M19 15h3"/>'),
  users: _svg('<path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/>'),
  list: _svg('<path d="M8 6h13"/><path d="M8 12h13"/><path d="M8 18h13"/><path d="M3 6h.01"/><path d="M3 12h.01"/><path d="M3 18h.01"/>'),
  bookX: _svg('<path d="M2 3h6a4 4 0 0 1 4 4v14a3 3 0 0 0-3-3H2z"/><path d="M22 3h-6a4 4 0 0 0-4 4v14a3 3 0 0 1 3-3h7z"/>'),
  check: _svg('<path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/>'),
  star: _svg('<polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/>'),
  clock: _svg('<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>'),
  brain: _svg('<path d="M12 20a7 7 0 0 1-7-7V7a4 4 0 0 1 7-2.65A4 4 0 0 1 19 7v6a7 7 0 0 1-7 7z"/><path d="M12 4.35V20"/>'),
};

/* 批改中提示默认隐藏（提交批改时由脚本显示） */
$("grading-box").style.display = "none";

async function api(url, options = {}) {
  const opts = Object.assign({}, options);
  opts.headers = Object.assign(
    { Authorization: "Bearer " + (localStorage.getItem("token") || "") },
    options.headers || {}
  );
  if (opts.jsonBody !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(opts.jsonBody);
    delete opts.jsonBody;
  }
  let resp;
  try {
    resp = await fetch(url, opts);
  } catch (e) {
    // T-E10 ②：网络层失败给出可读原因，不再统一吞成“请求失败”
    throw new Error("无法连接服务器，请确认服务已启动后重试");
  }
  if (resp.status === 401) {
    localStorage.clear();
    location.href = "/";
    throw new Error("登录已过期，请重新登录");
  }
  const data = await resp.json().catch(() => null);
  if (!resp.ok) {
    throw new Error((data && data.msg) || `请求失败（HTTP ${resp.status} ${resp.statusText}）`);
  }
  if (!data) throw new Error("服务器返回内容无法解析");
  if (data.code !== 0) throw new Error(data.msg || "请求失败（服务器未返回具体原因）");
  return data.data;
}

/* ---------- 登录态 & 导航 ---------- */
const user = JSON.parse(localStorage.getItem("user") || "null");
if (!user) location.href = "/";
$("username-label").textContent = user.username;
$("username-label").title = user.username;
if ($("user-avatar")) $("user-avatar").textContent = String(user.username || "U").charAt(0).toUpperCase();
$("role-tag").textContent = user.role === "admin" ? "管理员" : "学生";
$("role-tag").className = "role-tag " + (user.role === "admin" ? "admin" : "");
if (user.role === "admin") {
  $("nav-knowledge").style.display = "";
  $("nav-dashboard").style.display = "";
  if ($("nav-admin-label")) $("nav-admin-label").style.display = "";
}

/* 进入页面即拉取错题总数，让侧边栏与错题本标题直接显示数量 */
refreshMistakeCount();

/* 顶栏标题随当前视图联动 */
const VIEW_META = {
  grade: ["作业批改", "上传作业图片，AI 结合知识库逐题批改"],
  mistakes: ["我的错题本", "自动收录错题，支持重练与同类新题巩固"],
  knowledge: ["知识库管理", "上传与管理教材资料，配置 RAG 检索范围"],
  dashboard: ["数据看板", "平台使用情况与学情数据总览"],
};

document.querySelectorAll(".nav button").forEach((btn) => {
  btn.onclick = () => {
    document.querySelectorAll(".nav button").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".view").forEach((v) => v.classList.remove("active"));
    btn.classList.add("active");
    $("view-" + btn.dataset.view).classList.add("active");
    const meta = VIEW_META[btn.dataset.view];
    if (meta && $("topbar-title")) {
      $("topbar-title").textContent = meta[0];
      $("topbar-sub").textContent = meta[1];
    }
    window.scrollTo({ top: 0, behavior: "smooth" });
    if (btn.dataset.view === "mistakes") { loadMistakes(); loadReviewPlan(); }
    if (btn.dataset.view === "knowledge") loadKnowledge();
    if (btn.dataset.view === "dashboard") loadDashboard();
  };
});
$("logout-btn").onclick = () => { localStorage.clear(); location.href = "/"; };

/* ---------- 模态框 ---------- */
function showModal(title, html) {
  $("modal-title").textContent = title;
  $("modal-body").innerHTML = html;
  $("modal-mask").classList.add("show");
}
$("modal-close").onclick = () => $("modal-mask").classList.remove("show");
$("modal-mask").onclick = (e) => {
  if (e.target === $("modal-mask")) $("modal-mask").classList.remove("show");
};

/* ============ 五级级联选择器（T-B03：地区→学段→学科→教材版本→年级） ============ */
/*
 * 字典接口约定（T-B01，见任务卡片第九节）：GET /api/dict，按上级取值返回下级候选：
 *   无参数                          → { regions: {省:[市…]}, stages: [...], defaults: {...} }
 *   ?stage=初中                     → { subjects: [...] }（subjects[stage]，小学不含物理/化学/生物）
 *   ?stage=初中&subject=数学        → { textbooks: [...] }（textbooks[stage]，按学段下发）
 *   ?stage=初中&textbook=人教版     → { grades: [...] }（grades[stage]）
 * 接口未就绪（404/500/网络异常）时自动降级为前端内置字典，保证页面可用、不白屏。
 * 内置字典与 data/dict.json 初始骨架保持一致；/api/dict 上线后自动切换为服务端数据。
 */
const FALLBACK_DICT = {
  regions: ["福建省", "广东省", "江苏省", "浙江省"],
  stages: ["小学", "初中", "高中"],
  subjects: {
    "小学": ["语文", "数学", "英语", "科学", "道德与法治"],
    "初中": ["语文", "数学", "英语", "物理", "化学", "生物", "道德与法治", "历史", "地理"],
    "高中": ["语文", "数学", "英语", "物理", "化学", "生物", "思想政治", "历史", "地理"],
  },
  textbooksByStage: {
    "小学": ["人教版", "北师大版", "苏教版", "沪教版"],
    "初中": ["人教版", "人教版（2024）", "北师大版", "北师大版（2024）", "华东师大版", "苏科版", "沪科版"],
    "高中": ["人教版", "苏教版", "北师大版", "沪科版"],
  },
  grades: {
    "小学": ["一年级上", "一年级下", "二年级上", "二年级下", "三年级上", "三年级下",
             "四年级上", "四年级下", "五年级上", "五年级下", "六年级上", "六年级下"],
    "初中": ["七年级上", "七年级下", "八年级上", "八年级下", "九年级上", "九年级下"],
    "高中": ["高一上", "高一下", "高二上", "高二下", "高三上", "高三下"],
  },
};
// 系统默认选择（与 dict.json 骨架 defaults 一致）：福建省 / 初中 / 数学 / 人教版 / 七年级上
const CASCADE_SYS_DEFAULT = { region: "福建省", stage: "初中", subject: "数学", textbook: "人教版", grade: "七年级上" };

let dictRemoteOK = null; // null=未探测，true=接口可用，false=已降级
/* 探测字典接口根节点：返回原始对象（含 regions/stages/defaults），失败返回 null */
async function dictRoot() {
  try {
    const data = await api("/api/dict");
    if (data && typeof data === "object") { dictRemoteOK = true; return data; }
  } catch (e) { /* 接口未就绪，走内置字典 */ }
  dictRemoteOK = false;
  return null;
}
/* 拉取下级候选：优先服务端，异常或缺字段时回退内置字典 */
async function dictOptions(key, query, fallback) {
  try {
    const data = await api("/api/dict?" + new URLSearchParams(query).toString());
    const arr = Array.isArray(data) ? data : data[key];
    if (Array.isArray(arr) && arr.length) { dictRemoteOK = true; return arr; }
  } catch (e) { /* 接口未就绪，走内置字典 */ }
  dictRemoteOK = false;
  return fallback;
}

const fbSubjects = (stage) => FALLBACK_DICT.subjects[stage] || [];
const fbTextbooks = (stage) => FALLBACK_DICT.textbooksByStage[stage] || [];
const fbGrades = (stage) => FALLBACK_DICT.grades[stage] || [];
const fbAllSubjects = () => [...new Set(Object.values(FALLBACK_DICT.subjects).flat())];
const fbAllTextbooks = () => [...new Set(Object.values(FALLBACK_DICT.textbooksByStage).flat())];
const fbAllGrades = () => [...new Set(Object.values(FALLBACK_DICT.grades).flat())];

function fillSelect(sel, items, allLabel) {
  sel.innerHTML = "";
  if (allLabel) sel.append(new Option(allLabel, ""));
  items.forEach((t) => sel.append(new Option(t, t)));
}

let dictBannerShown = false; // T-E10 ③：降级提示只在页面展示一次
function updateDictNote() {
  const note = $("dict-note");
  if (note) {
    note.textContent = dictRemoteOK === false
      ? "⚠️ 字典接口未就绪，当前使用前端内置字典；/api/dict 上线后将自动切换为服务端数据。"
      : "";
  }
  const banner = $("dict-banner");
  if (banner && dictRemoteOK === false && !dictBannerShown) {
    banner.textContent =
      "⚠️ 字典接口（/api/dict）暂不可用，已自动降级为前端内置字典，批改与筛选功能不受影响。";
    banner.style.display = "";
    dictBannerShown = true;
  }
}

/*
 * 通用五级级联。opts.all=true 时每级带“全部”选项（错题筛选栏）；
 * opts.prefKey 非空时持久化上次选择并按“上次选择 > 系统默认”恢复（批改页）。
 * 上级变更时下级选项整体重建（收窄），不残留脏值。
 */
function setupCascade(ids, opts = {}) {
  const el = {
    region: ids.region ? $(ids.region) : null,
    stage: $(ids.stage), subject: $(ids.subject),
    textbook: $(ids.textbook), grade: $(ids.grade),
  };
  const all = opts.all ? { stage: "全部学段", subject: "全部学科", textbook: "全部版本", grade: "全部年级" } : {};

  async function refreshSubjects(preset) {
    const stage = el.stage.value;
    const subs = (!stage && all.stage)
      ? fbAllSubjects()
      : await dictOptions("subjects", { stage }, fbSubjects(stage));
    fillSelect(el.subject, subs, all.subject);
    if (preset && subs.includes(preset)) el.subject.value = preset;
    await refreshTextbooks();
  }
  async function refreshTextbooks(preset) {
    const stage = el.stage.value, subject = el.subject.value;
    const tbs = (!subject && all.subject)
      ? (stage ? fbTextbooks(stage) : fbAllTextbooks())
      : await dictOptions("textbooks", { stage, subject }, fbTextbooks(stage));
    fillSelect(el.textbook, [...new Set(tbs)], all.textbook);
    if (preset && [...el.textbook.options].some((o) => o.value === preset)) el.textbook.value = preset;
    await refreshGrades();
  }
  async function refreshGrades(preset) {
    const stage = el.stage.value;
    const grades = (!stage && all.stage)
      ? fbAllGrades()
      : await dictOptions("grades",
          { stage, subject: el.subject.value, textbook: el.textbook.value }, fbGrades(stage));
    fillSelect(el.grade, grades, all.grade);
    if (preset && grades.includes(preset)) el.grade.value = preset;
  }

  function current() {
    return {
      region: el.region ? el.region.value : "",
      stage: el.stage.value, subject: el.subject.value,
      textbook: el.textbook.value, grade: el.grade.value,
    };
  }
  function savePref() {
    if (opts.prefKey) localStorage.setItem(opts.prefKey, JSON.stringify(current()));
  }

  el.stage.onchange = () => { refreshSubjects(); savePref(); };
  el.subject.onchange = () => { refreshTextbooks(); savePref(); };
  el.textbook.onchange = () => { refreshGrades(); savePref(); };
  el.grade.onchange = savePref;
  if (el.region) el.region.onchange = savePref;

  async function init() {
    // 一次根节点探测：regions（对象则取省名）/ stages / defaults；失败走内置字典
    const root = await dictRoot();
    const regionsRaw = root && root.regions;
    const regions = regionsRaw
      ? (Array.isArray(regionsRaw) ? regionsRaw : Object.keys(regionsRaw))
      : FALLBACK_DICT.regions;
    const stages = (root && Array.isArray(root.stages) && root.stages.length)
      ? root.stages : FALLBACK_DICT.stages;
    const sysDefault = (root && root.defaults && typeof root.defaults === "object")
      ? Object.assign({}, CASCADE_SYS_DEFAULT, root.defaults) : CASCADE_SYS_DEFAULT;
    const pref = opts.prefKey
      ? (JSON.parse(localStorage.getItem(opts.prefKey) || "null") || sysDefault)
      : null;
    if (el.region) {
      fillSelect(el.region, regions);
      if (pref && regions.includes(pref.region)) el.region.value = pref.region;
    }
    fillSelect(el.stage, stages, all.stage);
    if (pref && stages.includes(pref.stage)) el.stage.value = pref.stage;
    await refreshSubjects(pref && pref.subject);
    if (pref && [...el.textbook.options].some((o) => o.value === pref.textbook)) {
      el.textbook.value = pref.textbook;
      await refreshGrades();
      if ([...el.grade.options].some((o) => o.value === pref.grade)) el.grade.value = pref.grade;
    }
    updateDictNote();
  }
  return { init, current, el };
}

/* 批改页级联（记忆上次选择）与错题筛选级联（各级可选“全部”） */
const gradeCascade = setupCascade(
  { region: "c-region", stage: "c-stage", subject: "c-subject", textbook: "c-textbook", grade: "c-grade" },
  { prefKey: "cascade_pref" }
);
const filterCascade = setupCascade(
  { stage: "f-stage", subject: "f-subject", textbook: "f-textbook", grade: "f-grade" },
  { all: true }
);
gradeCascade.init();
filterCascade.init();

/* ============ 限定检索资料（多选） ============ */
async function loadDocPicker(containerId) {
  const el = $(containerId);
  if (!el) return;
  const checked = new Set(selectedDocIds(containerId));
  el.innerHTML = '<span class="empty-mini">加载资料列表…</span>';
  try {
    const docs = await api("/api/knowledge/docs");
    if (!docs.length) {
      el.innerHTML = '<span class="empty-mini">知识库暂无资料</span>';
      return;
    }
    el.innerHTML = docs.map((d) => {
      const tags = [d.stage, d.textbook_version].filter(Boolean).join(" · ");
      const label = escapeHtml(d.filename) + (tags ? `（${escapeHtml(tags)}）` : "");
      return `<label class="doc-check" title="${escapeHtml(d.filename)}">
        <input type="checkbox" value="${d.id}" ${checked.has(Number(d.id)) ? "checked" : ""}>
        <span>${label}</span>
      </label>`;
    }).join("");
  } catch (e) {
    el.innerHTML = '<span class="empty-mini">资料列表加载失败</span>';
  }
}

function selectedDocIds(containerId) {
  const el = $(containerId);
  if (!el) return [];
  return [...el.querySelectorAll('input[type="checkbox"]:checked')].map((i) => Number(i.value));
}

loadDocPicker("c-docs");

/* ============ 知识库标签选项与 RAG 筛选 ============ */
const kStageOptions = FALLBACK_DICT.stages;
const kTextbookAllOptions = [...new Set(Object.values(FALLBACK_DICT.textbooksByStage).flat())];

function stageOptionsHtml(selected) {
  const opts = ['<option value="">通用</option>'];
  kStageOptions.forEach((s) => {
    opts.push(`<option value="${escapeHtml(s)}" ${s === selected ? "selected" : ""}>${escapeHtml(s)}</option>`);
  });
  return opts.join("");
}

function textbookOptionsHtml(selected, stage) {
  const list = stage ? (FALLBACK_DICT.textbooksByStage[stage] || []) : kTextbookAllOptions;
  const opts = ['<option value="">通用</option>'];
  list.forEach((t) => {
    opts.push(`<option value="${escapeHtml(t)}" ${t === selected ? "selected" : ""}>${escapeHtml(t)}</option>`);
  });
  return opts.join("");
}

function initKnowledgeFilter() {
  fillSelect($("k-stage-filter"), kStageOptions, "全部");
  fillSelect($("k-textbook-filter"), kTextbookAllOptions, "全部");
  $("k-stage-filter").onchange = () => {
    const stage = $("k-stage-filter").value;
    fillSelect($("k-textbook-filter"), stage ? FALLBACK_DICT.textbooksByStage[stage] || [] : kTextbookAllOptions, "全部");
  };
}

/* ============ 分页（T-E10 ①，与后端 D-08 的 page/page_size 约定一致） ============ */
const PAGE_SIZE = 20;

function renderPager(el, data, onGo) {
  if (!el) return;
  const total = Number(data.total || 0);
  const page = Number(data.page || 1);
  const size = Number(data.page_size || PAGE_SIZE);
  const pages = Math.max(1, Math.ceil(total / size));
  if (!total) { el.innerHTML = ""; return; }
  el.innerHTML = `
    <button class="mini-btn" data-go="prev" ${page <= 1 ? "disabled" : ""}>← 上一页</button>
    <span class="pager-info">第 ${page} / ${pages} 页，共 ${total} 条</span>
    <button class="mini-btn" data-go="next" ${page >= pages ? "disabled" : ""}>下一页 →</button>`;
  el.querySelectorAll("button[data-go]").forEach((btn) => {
    btn.onclick = () => onGo(btn.dataset.go === "prev" ? page - 1 : page + 1);
  });
}

/* ============ 作业批改 ============ */
const uploader = $("uploader");
const imageInput = $("image-input");
uploader.onclick = () => imageInput.click();
["dragover", "dragenter"].forEach((ev) =>
  uploader.addEventListener(ev, (e) => { e.preventDefault(); uploader.classList.add("drag"); })
);
["dragleave", "drop"].forEach((ev) =>
  uploader.addEventListener(ev, (e) => { e.preventDefault(); uploader.classList.remove("drag"); })
);
uploader.addEventListener("drop", (e) => {
  const file = e.dataTransfer.files[0];
  if (file) handleImage(file);
});
imageInput.onchange = () => imageInput.files[0] && handleImage(imageInput.files[0]);

async function handleImage(file) {
  if (!file.type.startsWith("image/")) return toast("请选择图片文件", "error");
  const fd = new FormData();
  fd.append("image", file);
  // 携带当前所选学科/学段：数学启用公式规范化与 AI 校正；英语优化中英文识别
  try {
    const sel = gradeCascade.current();
    if (sel.subject) fd.append("subject", sel.subject);
    if (sel.stage) fd.append("stage", sel.stage);
  } catch (e) { /* 级联尚未就绪时按通用模式识别 */ }
  $("ocr-note").textContent = "图片上传中，正在进行 OCR 识别（请稍候）…";
  $("grade-btn").disabled = true;
  try {
    const data = await api("/api/homework/upload", { method: "POST", body: fd });
    currentImage = { image_name: data.image_name, image_url: data.image_url };
    $("image-preview").src = imgUrl(data.image_url);
    $("image-preview").style.display = "";
    if (data.ocr_text) $("question-text").value = data.ocr_text;
    $("ocr-note").textContent =
      (["rapidocr", "tesseract"].includes(data.ocr_engine) ? "✅ 本地 OCR 识别完成，"
        : data.ocr_engine === "vlm" ? "✅ 视觉大模型 OCR 识别完成，" : "ℹ️ ") +
      (data.ocr_note || "请核对并可手动修改识别内容后再提交批改。");
  } catch (e) {
    $("ocr-note").textContent = "";
    toast(e.message, "error");
  } finally {
    $("grade-btn").disabled = false;
  }
}

$("grade-btn").onclick = async () => {
  const text = $("question-text").value.trim();
  if (!text) return toast("请先上传图片识别，或手动录入题目内容", "error");
  $("grading-box").style.display = "";
  $("result-area").innerHTML = "";
  $("grade-btn").disabled = true;
  try {
    const sel = gradeCascade.current();
    lastGradeMeta = {
      subject: sel.subject, grade: sel.grade, stage: sel.stage,
      textbook_version: sel.textbook, region: sel.region,
    };
    const data = await api("/api/homework/grade", {
      method: "POST",
      jsonBody: {
        // 完整五级参数（T-B03）；stage/textbook_version/region 待 T-B02 落地后由后端消费
        region: sel.region,
        stage: sel.stage,
        subject: sel.subject,
        textbook_version: sel.textbook,
        grade: sel.grade,
        question_text: text,
        image_name: currentImage ? currentImage.image_name : null,
        doc_ids: selectedDocIds("c-docs"),
      },
    });
    renderResult(data);
    loadRecords(1);
    const wrongCount = Number(data.wrong_count) || 0;
    const incompleteCount = Number(data.incomplete_count) || 0;
    const unknownCount = Number(data.unknown_count) || 0;
    const correctCount = Number(data.correct_count) || 0;
    if (wrongCount > 0) {
      toast(`批改完成，已自动收录 ${wrongCount} 道错题到错题本`, "success");
    } else if (incompleteCount > 0) {
      toast(`批改完成，有 ${incompleteCount} 道题题目不全无法判定，请补全题目后重新批改`, "error");
    } else if (unknownCount > 0) {
      toast(`批改完成，有 ${unknownCount} 道题未判定对错，请查看参考答案`, "error");
    } else if (correctCount > 0) {
      toast("批改完成，全部正确，太棒了！", "success");
    } else {
      toast("批改完成，请查看批改结果", "");
    }
  } catch (e) {
    toast(e.message, "error");
  } finally {
    $("grading-box").style.display = "none";
    $("grade-btn").disabled = false;
  }
};

let lastGradeMeta = null;
let lastGradeQuestions = [];

const _INCOMPLETE_PATTERN = /题目不全|题目内容不完整|题干不完整|题目信息不足|内容残缺|无法识别|无法确定原题|未完整显示|没有完整显示|没有完整识别/;

/* 题目是否不全：优先用后端标记；旧记录按题干/解析/总评文案兜底判断 */
function isIncompleteQuestion(q, result) {
  if (q && q.question_incomplete === true) return true;
  if (q && q.is_correct === true) return false;
  const text = [
    q && q.question, q && q.error_reason, q && q.analysis,
    result && result.overall_comment,
  ].filter(Boolean).join(" ");
  return _INCOMPLETE_PATTERN.test(text);
}

function gradeBadgeHtml(q, result) {
  if (q.is_correct === true) return '<span class="q-badge right">✔ 回答正确</span>';
  if (q.is_correct === false) return '<span class="q-badge wrong">✘ 回答错误</span>';
  if (isIncompleteQuestion(q, result)) return '<span class="q-badge incomplete">⚠ 题目不全</span>';
  return '<span class="q-badge unknown">— 仅提供参考答案</span>';
}

function renderResult(data) {
  const r = data.result || {};
  const hasScore = r.score !== null && r.score !== undefined && r.score !== "";
  const scoreHtml = hasScore
    ? `<div class="score-num ${Number(r.score) < 60 ? "warn" : ""}">${escapeHtml(r.score)}</div>`
    : "";
  const contexts = (data.contexts || []).map(
    (c, i) => `<div class="context-item">
        <span class="context-src">[资料${i + 1}] 《${escapeHtml(c.doc_name)}》 相关度 ${c.score}</span><br>
        ${escapeHtml(c.content).slice(0, 220)}…
      </div>`
  ).join("");

  lastGradeQuestions = r.questions || [];
  const questions = lastGradeQuestions.map((q, idx) => {
    const correct = q.is_correct;
    const cls = correct === true ? "" : correct === false ? "wrong" : "unknown";
    const badge = gradeBadgeHtml(q, r);
    const field = (label, val) =>
      val ? `<p><span class="label">${label}</span>${escapeHtml(val)}</p>` : "";
    return `<div class="q-card ${cls}">
      <div class="q-head"><strong>📝 ${escapeHtml(q.question || "题目")}</strong>${badge}</div>
      <div class="q-body">
        ${field("学生作答：", q.student_answer)}
        ${field("参考答案：", q.correct_answer)}
        ${q.knowledge_point ? `<span class="kp-tag">🔖 ${escapeHtml(q.knowledge_point)}</span>` : ""}
        ${field("错误原因：", q.error_reason)}
        ${field("解析：", q.analysis)}
        ${field("得分：", q.score)}
      </div>
      <div class="q-actions">
        <button class="mini-btn" onclick="openAiQuestionFromResult(${idx})">🤖 同类新题</button>
      </div>
    </div>`;
  }).join("");

  $("result-area").innerHTML = `
    <div class="card">
      <div class="card-title">
        <span class="t-ic coral">${ICON.target}</span>
        <div class="t-text">批改结果<small class="sub">AI 逐题判定对错、定位错因并给出参考答案与解析</small></div>
      </div>
      <div class="score-hero">
        ${scoreHtml}
        <div><strong style="font-size:15px;">AI 总评：</strong>${escapeHtml(r.overall_comment || "")}</div>
      </div>
      ${contexts ? `<div class="context-box"><strong>📚 本次批改参考的知识库资料</strong>${contexts}</div>` : ""}
      ${questions || '<p style="color:var(--text-3);margin-top:10px;">模型未返回逐题结果</p>'}
    </div>`;
}

/* ============ 批改记录（T-E10 ①：分页展示，默认每页 20 条） ============ */
let recordPage = 1;

async function loadRecords(page = recordPage) {
  const listEl = $("record-list");
  const pagerEl = $("record-pager");
  listEl.innerHTML = '<div class="empty" style="padding:20px 0;"><span class="ico">⏳</span>加载中…</div>';
  try {
    const data = await api(`/api/records?page=${page}&page_size=${PAGE_SIZE}`);
    recordPage = data.page || 1;
    $("record-count-tip").textContent = `共 ${data.total} 条`;
    if (!data.items.length) {
      listEl.innerHTML = '<div class="empty" style="padding:20px 0;"><span class="ico">📋</span>还没有批改记录，先提交一份作业吧～</div>';
      pagerEl.innerHTML = "";
      return;
    }
    listEl.innerHTML = data.items.map((r) => `
      <div class="record-row">
        <span class="record-time">${escapeHtml(r.created_at || "")}</span>
        <span class="kp-tag">${escapeHtml(r.subject || "综合")}</span>
        ${r.grade ? `<span class="kp-tag">${escapeHtml(r.grade)}</span>` : ""}
        <span class="record-score">${r.score === null || r.score === undefined || r.score === "" ? "未评分" : escapeHtml(r.score) + " 分"}</span>
        <button class="mini-btn done" data-detail="${r.id}">📖 查看详情</button>
        ${r.image_url ? `<button class="mini-btn" data-img="${escapeHtml(r.image_url)}">查看原图</button>` : ""}
      </div>`).join("");
    listEl.querySelectorAll("button[data-img]").forEach((btn) => {
      btn.onclick = () => showImage(btn.dataset.img);
    });
    listEl.querySelectorAll("button[data-detail]").forEach((btn) => {
      btn.onclick = () => openRecordDetail(Number(btn.dataset.detail));
    });
    renderPager(pagerEl, data, loadRecords);
  } catch (e) {
    listEl.innerHTML = "";
    pagerEl.innerHTML = "";
    toast(e.message, "error");
  }
}

async function openRecordDetail(id) {
  showModal("批改详情", '<p style="color:var(--text-3);padding:8px 0;">加载中…</p>');
  try {
    const r = await api(`/api/records/${id}`);
    const res = r.result || {};
    const meta = [r.stage, r.subject, r.textbook_version, r.grade].filter(Boolean)
      .map((x) => `<span class="kp-tag">${escapeHtml(x)}</span>`).join("");
    const hasScore = res.score !== null && res.score !== undefined && res.score !== "";
    const field = (label, val) =>
      val ? `<p><span class="label">${label}</span>${escapeHtml(val)}</p>` : "";
    const questions = (res.questions || []).map((q) => {
      const correct = q.is_correct;
      const cls = correct === true ? "" : correct === false ? "wrong" : "unknown";
      const badge = gradeBadgeHtml(q, res);
      return `<div class="q-card ${cls}">
        <div class="q-head"><strong>📝 ${escapeHtml(q.question || "题目")}</strong>${badge}</div>
        <div class="q-body">
          ${field("我的作答：", q.student_answer)}
          ${field("参考答案：", q.correct_answer)}
          ${q.knowledge_point ? `<span class="kp-tag">🔖 ${escapeHtml(q.knowledge_point)}</span>` : ""}
          ${field("错误原因：", q.error_reason)}
          ${field("解析：", q.analysis)}
          ${field("得分：", q.score)}
        </div>
      </div>`;
    }).join("");
    const html = `
      <div class="quiz-meta">
        ${meta}
        <span class="kp-tag">${escapeHtml(r.created_at || "")}</span>
        ${hasScore ? `<span class="kp-tag">得分 ${escapeHtml(res.score)}</span>` : ""}
      </div>
      ${res.overall_comment ? `<div class="quiz-tip"><strong>AI 总评：</strong>${escapeHtml(res.overall_comment)}</div>` : ""}
      ${r.question_text ? `<div class="practice-question"><strong>提交内容：</strong><br>${escapeHtml(r.question_text)}</div>` : ""}
      ${questions || '<p style="color:var(--text-3);padding:8px 0;">该记录暂无逐题解析</p>'}
      ${r.image_url ? `<img class="preview-img" src="${escapeHtml(imgUrl(r.image_url))}" alt="作业原图">` : ""}`;
    showModal("批改详情", html);
  } catch (e) {
    showModal("批改详情", `<p style="color:var(--danger);padding:8px 0;">${escapeHtml(e.message)}</p>`);
    toast(e.message, "error");
  }
}

loadRecords(1);

/* ============ 错题本 ============ */
let mistakePage = 1;
let mistakeCache = [];
$("filter-btn").onclick = () => { mistakePage = 1; loadMistakes(1); loadReviewPlan(); };

/* 错题数量展示：侧边栏徽标 + 页面标题徽标 + 筛选结果提示 */
function _setBadge(el, count) {
  if (!el) return;
  const n = Number(count) || 0;
  el.textContent = n > 99 ? "99+" : String(n);
  el.classList.toggle("is-zero", n === 0);
}

function updateMistakeCount(total, params, masteredCount) {
  const n = Number(total) || 0;
  _setBadge($("nav-mistake-badge"), n);
  if ($("mistake-total-badge")) {
    $("mistake-total-badge").textContent = `共 ${n} 道`;
    $("mistake-total-badge").classList.toggle("is-zero", n === 0);
  }
  if ($("mistake-mastered-badge") && masteredCount !== undefined && masteredCount !== null) {
    const m = Number(masteredCount) || 0;
    $("mistake-mastered-badge").textContent = `已掌握 ${m} 道`;
    $("mistake-mastered-badge").classList.toggle("is-zero", m === 0);
  }
  if ($("mistake-count-hint")) {
    const filtered = params && Array.from(params.keys()).some((k) =>
      ["stage", "subject", "grade", "textbook_version", "mastered", "keyword"].includes(k)
      && String(params.get(k) || "").trim() !== "");
    $("mistake-count-hint").textContent = filtered
      ? `筛选结果 ${n} 道`
      : `共 ${n} 道错题`;
  }
}

/* 单独拉取错题总数与已掌握数量（登录后 / 批改完成后刷新徽标） */
async function refreshMistakeCount() {
  try {
    const [all, mastered] = await Promise.all([
      api("/api/mistakes?page=1&page_size=1"),
      api("/api/mistakes?page=1&page_size=1&mastered=1"),
    ]);
    updateMistakeCount(all.total, null, mastered.total);
  } catch (e) { /* 数量展示失败不打断主流程 */ }
}

async function loadMistakes(page = mistakePage) {
  const fsel = filterCascade.current();
  const params = new URLSearchParams({
    // 多级筛选（T-B03）；stage/grade/textbook_version 待 T-B02 后由后端生效，subject 立即生效
    stage: fsel.stage,
    subject: fsel.subject,
    grade: fsel.grade,
    textbook_version: fsel.textbook,
    mastered: $("f-mastered").value,
    keyword: $("f-keyword").value.trim(),
  });
  params.set("page", page);
  params.set("page_size", PAGE_SIZE);
  const listEl = $("mistake-list");
  const pagerEl = $("mistake-pager");
  listEl.innerHTML = '<div class="empty"><span class="ico">⏳</span>加载中…</div>';
  try {
    const data = await api("/api/mistakes?" + params.toString());
    const items = data.items || [];
    mistakeCache = items;
    mistakePage = data.page || 1;
    updateMistakeCount(data.total, params);
    if (!items.length) {
      listEl.innerHTML = '<div class="empty"><span class="ico">📭</span>还没有错题，去批改一份作业吧～</div>';
      pagerEl.innerHTML = "";
      return;
    }
    listEl.innerHTML = items.map((m) => `
      <div class="mistake-card">
        <div class="mistake-head">
          <div>
            <span class="kp-tag">${escapeHtml(m.subject || "综合")}</span>
            ${m.grade ? `<span class="kp-tag">${escapeHtml(m.grade)}</span>` : ""}
            ${m.knowledge_point ? `<span class="kp-tag">🔖 ${escapeHtml(m.knowledge_point)}</span>` : ""}
            <span class="kp-tag score-tag" title="错题评分（1-10，越高越需优先复习）">🎯 错题评分 ${m.mistake_score || 5}/10</span>
            ${m.source === "ai_similar" ? '<span class="kp-tag ai-tag">🤖 同类新题</span>' : ""}
            <span class="mistake-meta">${escapeHtml(m.created_at)}</span>
          </div>
          <div class="mistake-actions">
            ${m.mastered ? '<span class="mastered-stamp">✅ 已掌握</span>' : ""}
            <select class="score-select" title="调整错题评分" onchange="rateMistake(${m.id}, this.value)">
              ${mistakeScoreOptions(m.mistake_score)}
            </select>
            <button class="mini-btn" onclick="openPractice(${m.id})">🔁 重练</button>
            <button class="mini-btn" onclick="openAiQuestion(${m.id})">🤖 同类新题</button>
            <button class="mini-btn del" onclick="deleteMistake(${m.id})">删除</button>
          </div>
        </div>
        ${!m.mastered ? `<div class="mastery-progress">🎯 掌握进度：答对原题 ${m.passed_original ? "✅" : "⬜"} ＋ 答对 1 道同类新题 ${m.passed_similar ? "✅" : "⬜"} → 自动判定「已掌握」</div>` : ""}
        <p><span class="label" style="color:var(--text-3);font-size:12px;font-weight:700;">题目：</span>${escapeHtml(m.question)}</p>
        ${m.student_answer ? `<p><span class="label" style="color:var(--danger);font-size:12px;font-weight:700;">我的作答：</span>${escapeHtml(m.student_answer)}</p>` : ""}
        <p><span class="label" style="color:var(--success);font-size:12px;font-weight:700;">正确答案：</span>${escapeHtml(m.correct_answer || "")}</p>
        ${m.error_reason ? `<p><span class="label" style="color:var(--text-3);font-size:12px;font-weight:700;">错误原因：</span>${escapeHtml(m.error_reason)}</p>` : ""}
        <p><span class="label" style="color:var(--text-3);font-size:12px;font-weight:700;">解析：</span>${escapeHtml(m.analysis || "")}</p>
        ${m.image_url ? `<img class="thumb" src="${escapeHtml(imgUrl(m.image_url))}" onclick="showImage('${m.image_url}')" alt="原图">` : ""}
      </div>`).join("");
    renderPager(pagerEl, data, loadMistakes);
  } catch (e) {
    listEl.innerHTML = "";
    pagerEl.innerHTML = "";
    toast(e.message, "error");
  }
}

function mistakeScoreOptions(current) {
  const cur = Math.max(1, Math.min(10, parseInt(current || 5, 10) || 5));
  return Array.from({ length: 10 }, (_, i) => i + 1)
    .map((n) => `<option value="${n}" ${n === cur ? "selected" : ""}>评分 ${n}</option>`)
    .join("");
}

async function rateMistake(id, value) {
  try {
    await api(`/api/mistakes/${id}`, { method: "PUT", jsonBody: { mistake_score: Number(value) } });
    toast(`错题评分已更新为 ${value} 分`, "success");
    loadMistakes();
  } catch (e) { toast(e.message, "error"); }
}

async function deleteMistake(id) {
  if (!confirm("确定删除这条错题吗？")) return;
  try {
    await api(`/api/mistakes/${id}`, { method: "DELETE" });
    toast("已删除", "success");
    loadMistakes();
  } catch (e) { toast(e.message, "error"); }
}

function showImage(url) {
  showModal("作业原图", `<img src="${escapeHtml(imgUrl(url))}" alt="作业原图">`);
}

/* ============ 知识库管理 ============ */
async function loadKnowledge() {
  try {
    const stats = await api("/api/knowledge/stats");
    $("folder-path").textContent = "📂 " + stats.folder;
    $("kb-stats").innerHTML = `
      <div class="stat-card tone-blue"><span class="stat-ico">${ICON.database}</span><div class="num">${stats.doc_count}</div><div class="lbl">入库资料数</div></div>
      <div class="stat-card tone-violet"><span class="stat-ico">${ICON.layers}</span><div class="num">${stats.chunk_count}</div><div class="lbl">知识切片数（向量）</div></div>
      <div class="stat-card tone-green"><span class="stat-ico">${ICON.plug}</span><div class="num">${stats.llm.configured ? "✅" : "⚠️"}</div>
        <div class="lbl">DeepSeek ${stats.llm.configured ? "已配置" : "未配置 Key"}</div></div>
      <div class="stat-card tone-amber"><span class="stat-ico">${ICON.cpu}</span><div class="num is-text">${escapeHtml(stats.llm.model || "-")}</div><div class="lbl">当前模型</div></div>`;
    renderDocs(stats.docs || []);
    loadDocPicker("c-docs");
    loadDocPicker("k-docs");
    const s = await api("/api/settings");
    $("set-baseurl").value = s.deepseek_base_url || "";
    $("set-model").value = s.deepseek_model || "";
    $("set-apikey").placeholder = s.deepseek_api_key_masked
      ? "已配置：" + s.deepseek_api_key_masked + "（留空不修改）"
      : "sk-...";
    if ($("set-ocr-model-size")) $("set-ocr-model-size").value = s.ocr_model_size || "medium";
    if ($("set-ocr-ai")) $("set-ocr-ai").checked = s.ocr_ai_correct !== false;
    if ($("set-vlm-enabled")) $("set-vlm-enabled").checked = !!s.vlm_ocr_enabled;
    if ($("set-vlm-baseurl")) $("set-vlm-baseurl").value = s.vlm_ocr_base_url || "";
    if ($("set-vlm-model")) $("set-vlm-model").value = s.vlm_ocr_model || "";
    if ($("set-vlm-apikey")) $("set-vlm-apikey").placeholder = s.vlm_ocr_api_key_masked
      ? "已配置：" + s.vlm_ocr_api_key_masked + "（留空不修改）"
      : "sk-...";
  } catch (e) { toast(e.message, "error"); }
}

function renderDocs(docs) {
  $("doc-count-tip").textContent = `共 ${docs.length} 份`;
  if (!docs.length) {
    $("doc-list").innerHTML = '<div class="empty"><span class="ico">📚</span>知识库还是空的，快上传教材或扫描文件夹吧</div>';
    return;
  }
  $("doc-list").innerHTML = docs.map((d) => `
    <div class="doc-row">
      <div class="doc-info">
        <div class="doc-name"><span class="doc-ic">${ICON.file}</span>${escapeHtml(d.filename)}
          <span class="source-tag ${d.source === "folder" ? "folder" : ""}">
            ${d.source === "folder" ? "文件夹" : "上传"}</span>
        </div>
        <div class="doc-meta">${d.chunk_count} 个切片 · 入库时间 ${escapeHtml(d.created_at)}</div>
        <div class="doc-labels">
          <select id="doc-stage-${d.id}">${stageOptionsHtml(d.stage || "")}</select>
          <select id="doc-textbook-${d.id}">${textbookOptionsHtml(d.textbook_version || "", d.stage || "")}</select>
          <button class="mini-btn done" onclick="saveDocLabels(${d.id})">保存标签</button>
          ${d.stage ? `<span class="label-chip">${escapeHtml(d.stage)}</span>` : ""}
          ${d.textbook_version ? `<span class="label-chip">${escapeHtml(d.textbook_version)}</span>` : ""}
        </div>
      </div>
      <button class="mini-btn del" onclick="deleteDoc(${d.id})">删除</button>
    </div>`).join("");
}

async function saveDocLabels(id) {
  const stage = document.getElementById("doc-stage-" + id).value;
  const textbook = document.getElementById("doc-textbook-" + id).value;
  try {
    await api(`/api/knowledge/${id}/labels`, {
      method: "PUT",
      jsonBody: { stage: stage || null, textbook_version: textbook || null },
    });
    toast("标签已保存", "success");
    loadKnowledge();
  } catch (e) { toast(e.message, "error"); }
}

async function deleteDoc(id) {
  if (!confirm("删除该资料会同时删除其全部切片，确定吗？")) return;
  try {
    await api(`/api/knowledge/${id}`, { method: "DELETE" });
    toast("已删除", "success");
    loadKnowledge();
  } catch (e) { toast(e.message, "error"); }
}

$("scan-btn").onclick = async () => {
  const btn = $("scan-btn");
  btn.disabled = true; btn.textContent = "扫描中…";
  try {
    const r = await api("/api/knowledge/scan", { method: "POST" });
    const parts = [];
    if (r.added.length) parts.push("新增 " + r.added.length + " 份：" + r.added.join("；"));
    if (r.removed.length) parts.push("移除 " + r.removed.length + " 份");
    if (r.failed.length) parts.push("失败：" + r.failed.join("；"));
    parts.push(`已存在 ${r.skipped} 份跳过`);
    toast(parts.join("；") || "没有发现新文件", r.failed.length ? "error" : "success");
    loadKnowledge();
  } catch (e) { toast(e.message, "error"); }
  finally { btn.disabled = false; btn.textContent = "🔄 扫描文件夹并入库"; }
};

/* 知识库拖拽 / 点选上传 */
const kbUploader = $("kb-uploader");
const kbInput = $("kb-file-input");
kbUploader.onclick = () => kbInput.click();
["dragover", "dragenter"].forEach((ev) =>
  kbUploader.addEventListener(ev, (e) => { e.preventDefault(); kbUploader.classList.add("drag"); }));
["dragleave", "drop"].forEach((ev) =>
  kbUploader.addEventListener(ev, (e) => { e.preventDefault(); kbUploader.classList.remove("drag"); }));
kbUploader.addEventListener("drop", (e) => e.dataTransfer.files.length && uploadKbFiles(e.dataTransfer.files));
kbInput.onchange = () => kbInput.files.length && uploadKbFiles(kbInput.files);

async function uploadKbFiles(fileList) {
  const fd = new FormData();
  [...fileList].forEach((f) => fd.append("files", f));
  $("kb-upload-result").innerHTML = "<p style='color:var(--text-3);padding:8px 0;'>解析、切片、向量化中，请稍候…</p>";
  try {
    const data = await api("/api/knowledge/upload", { method: "POST", body: fd });
    $("kb-upload-result").innerHTML = data.results.map((r) =>
      `<p style="padding:4px 0;color:${r.ok ? "var(--success)" : "var(--danger)"}">
        ${r.ok ? "✅" : "❌"} ${escapeHtml(r.filename)} — ${escapeHtml(r.msg)}</p>`
    ).join("");
    if (data.results.some((r) => r.ok)) { toast("资料入库成功", "success"); loadKnowledge(); }
  } catch (e) {
    $("kb-upload-result").innerHTML = "";
    toast(e.message, "error");
  }
}

function renderSearchGroups(items) {
  const groups = new Map();
  items.forEach((c) => {
    const key = c.doc_id !== null && c.doc_id !== undefined ? String(c.doc_id) : (c.doc_name || "未知资料");
    if (!groups.has(key)) groups.set(key, { name: c.doc_name || "未知资料", items: [] });
    groups.get(key).items.push(c);
  });
  let html = '<div class="context-box">';
  for (const [, g] of groups) {
    const first = g.items[0] || {};
    const tags = [
      first.stage ? `<span class="kp-tag">${escapeHtml(first.stage)}</span>` : "",
      first.textbook_version ? `<span class="kp-tag">${escapeHtml(first.textbook_version)}</span>` : "",
    ].join("");
    html += `<div class="context-group">
      <div class="context-group-head">📄 《${escapeHtml(g.name)}》
        <span class="sub">共 ${g.items.length} 段</span>${tags}
      </div>`;
    g.items.forEach((c) => {
      html += `<div class="context-item">
        <span class="context-src">[相关度 ${c.score}${c.chunk_index !== null && c.chunk_index !== undefined ? ` · 切片 ${c.chunk_index}` : ""}]</span>
        <div class="context-content">${escapeHtml(c.content)}</div>
      </div>`;
    });
    html += "</div>";
  }
  html += "</div>";
  return html;
}

$("search-btn").onclick = async () => {
  const q = $("search-query").value.trim();
  if (!q) return toast("请输入要检索的题目或知识点", "error");
  const stage = $("k-stage-filter").value;
  const textbook = $("k-textbook-filter").value;
  $("search-result").innerHTML = "<p style='color:var(--text-3);padding:8px 0;'>检索中…</p>";
  try {
    const items = await api("/api/knowledge/search", {
      method: "POST",
      jsonBody: {
        query: q,
        stage: stage || null,
        textbook_version: textbook || null,
        doc_ids: selectedDocIds("k-docs"),
      },
    });
    if (!items.length) {
      $("search-result").innerHTML = '<p style="padding:8px 0;color:var(--warning);">未检索到相关资料（可尝试更换关键词，或先向知识库添加教材）</p>';
      return;
    }
    $("search-result").innerHTML = renderSearchGroups(items);
  } catch (e) {
    $("search-result").innerHTML = "";
    toast(e.message, "error");
  }
};

/* RAG 检索页：图片上传 → OCR → 自动填入检索内容 */
const searchUploader = $("search-uploader");
const searchImageInput = $("search-image-input");
if (searchUploader && searchImageInput) {
  searchUploader.onclick = () => searchImageInput.click();
  ["dragover", "dragenter"].forEach((ev) =>
    searchUploader.addEventListener(ev, (e) => {
      e.preventDefault();
      searchUploader.classList.add("drag");
    })
  );
  ["dragleave", "drop"].forEach((ev) =>
    searchUploader.addEventListener(ev, (e) => {
      e.preventDefault();
      searchUploader.classList.remove("drag");
    })
  );
  searchUploader.addEventListener("drop", (e) => {
    const file = e.dataTransfer.files[0];
    if (file) handleSearchImage(file);
  });
  searchImageInput.onchange = () =>
    searchImageInput.files[0] && handleSearchImage(searchImageInput.files[0]);
}

async function handleSearchImage(file) {
  if (!file.type.startsWith("image/")) return toast("请选择图片文件", "error");
  const fd = new FormData();
  fd.append("image", file);
  $("search-ocr-note").textContent = "图片上传中，正在进行 OCR 识别…";
  try {
    const data = await api("/api/homework/upload", { method: "POST", body: fd });
    if (data.ocr_text) $("search-query").value = data.ocr_text;
    $("search-ocr-note").textContent = (["rapidocr", "tesseract"].includes(data.ocr_engine) ? "✅ 本地 OCR 识别完成，" : "ℹ️ ") +
      (data.ocr_text ? "已填入检索内容，可修改后点击「检索」。" : (data.ocr_note || "未识别到文字，请手动输入题目。"));
  } catch (e) {
    $("search-ocr-note").textContent = "";
    toast(e.message, "error");
  }
}

$("save-settings-btn").onclick = async () => {
  const body = {
    deepseek_api_key: $("set-apikey").value.trim(),
    deepseek_base_url: $("set-baseurl").value.trim(),
    deepseek_model: $("set-model").value.trim(),
  };
  if ($("set-ocr-model-size")) body.ocr_model_size = $("set-ocr-model-size").value;
  if ($("set-ocr-ai")) body.ocr_ai_correct = $("set-ocr-ai").checked;
  if ($("set-vlm-enabled")) body.vlm_ocr_enabled = $("set-vlm-enabled").checked;
  if ($("set-vlm-baseurl")) body.vlm_ocr_base_url = $("set-vlm-baseurl").value.trim();
  if ($("set-vlm-model")) body.vlm_ocr_model = $("set-vlm-model").value.trim();
  if ($("set-vlm-apikey") && $("set-vlm-apikey").value.trim()) {
    body.vlm_ocr_api_key = $("set-vlm-apikey").value.trim();
  }
  try {
    await api("/api/settings", { method: "PUT", jsonBody: body });
    toast("设置已保存", "success");
    $("set-apikey").value = "";
    if ($("set-vlm-apikey")) $("set-vlm-apikey").value = "";
    loadKnowledge();
  } catch (e) { toast(e.message, "error"); }
};

/* ============ 错题重练 ============ */
function openPractice(id) {
  const m = mistakeCache.find((x) => x.id === id);
  if (!m) return toast("错题不存在", "error");
  $("practice-body").innerHTML = `
    <div class="practice-question">${escapeHtml(m.question)}</div>
    <div class="form-item">
      <label>我的新作答</label>
      <textarea id="practice-answer" rows="4" placeholder="写下这道题的新答案"></textarea>
    </div>
    <div id="practice-feedback" class="practice-feedback"></div>
    <div class="row" style="margin-top:12px;">
      <button class="btn btn-primary" id="practice-submit">提交重练</button>
      <button class="btn btn-ghost" id="practice-reset" style="display:none;">再练一次</button>
    </div>`;
  $("practice-mask").classList.add("show");
  $("practice-submit").onclick = () => submitPractice(m);
  $("practice-reset").onclick = () => openPractice(m.id);
  $("practice-answer").focus();
}

function closePractice() {
  $("practice-mask").classList.remove("show");
}

$("practice-close").onclick = closePractice;
$("practice-mask").onclick = (e) => {
  if (e.target === $("practice-mask")) closePractice();
};

async function submitPractice(m) {
  const answer = $("practice-answer").value.trim();
  if (!answer) return toast("请先写下新作答", "error");
  const btn = $("practice-submit");
  btn.disabled = true;
  btn.textContent = "AI 批改中…";
  try {
    const data = await api(`/api/mistakes/${m.id}/practice`, {
      method: "POST", jsonBody: { answer },
    });
    const r = data.result || {};
    const q = (r.questions || [])[0] || {};
    const ok = data.is_correct;
    const mastered = data.mastered === true;
    const cls = ok === true ? "" : ok === false ? "wrong" : "unknown";
    const badge = ok === true ? (mastered ? "✅ 已掌握" : "✅ 原题答对") : ok === false ? "❌ 仍错误" : "⚠️ 未判定";
    const badgeCls = ok === true ? "right" : ok === false ? "wrong" : "unknown";
    const progress = ok === true
      ? (mastered
          ? "🎉 原题与同类新题均已答对，已自动标记为「已掌握」"
          : "💪 原题已通过！再答对 1 道「🤖 同类新题」即可自动标记为「已掌握」")
      : (ok === false ? "❌ 原题未通过，掌握进度已重置，继续加油" : "");
    $("practice-feedback").innerHTML = `
      <div class="q-card ${cls}">
        <div class="q-head"><span class="q-badge ${badgeCls}">${badge}</span></div>
        <div class="q-body">
          ${progress ? `<p><span class="label">掌握进度：</span>${progress}</p>` : ""}
          ${q.correct_answer ? `<p><span class="label">参考答案：</span>${escapeHtml(q.correct_answer)}</p>` : ""}
          ${q.analysis ? `<p><span class="label">解析：</span>${escapeHtml(q.analysis)}</p>` : ""}
          ${q.error_reason ? `<p><span class="label">错误原因：</span>${escapeHtml(q.error_reason)}</p>` : ""}
          ${data.next_review_at ? `<p><span class="label">📅 下次复习（SM-2 排期）：</span>${escapeHtml(String(data.next_review_at))}（间隔 ${data.interval_days} 天）</p>` : ""}
          ${r.overall_comment ? `<p><span class="label">评语：</span>${escapeHtml(r.overall_comment)}</p>` : ""}
        </div>
      </div>`;
    if (ok === true) {
      toast(mastered ? "恭喜，原题与同类新题均已答对，自动掌握！" : "原题答对了！再完成 1 道同类新题即可掌握", "success");
      loadMistakes();
    } else if (ok === false) {
      loadMistakes();
    }
    refreshMistakeCount();
    loadReviewPlan();
    $("practice-reset").style.display = "";
  } catch (e) {
    toast(e.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "提交重练";
  }
}

/* ============ 智能复习计划（遗忘曲线 + SM-2 间隔重复 + 贪心组卷） ============ */
function _reviewFilterParams() {
  const fsel = filterCascade.current();
  const qs = new URLSearchParams();
  if (fsel.stage) qs.set("stage", fsel.stage);
  if (fsel.subject) qs.set("subject", fsel.subject);
  if (fsel.grade) qs.set("grade", fsel.grade);
  if (fsel.textbook) qs.set("textbook_version", fsel.textbook);
  return qs;
}

async function loadReviewPlan() {
  const statsEl = $("review-stats");
  if (!statsEl) return;
  try {
    const qs = _reviewFilterParams().toString();
    const d = await api("/api/review/plan" + (qs ? "?" + qs : ""));
    renderReviewPlan(d);
  } catch (e) {
    /* 复习计划加载失败不影响错题本主流程 */
  }
}

function renderReviewPlan(d) {
  const statsEl = $("review-stats");
  if (!statsEl) return;
  statsEl.innerHTML = `
    <div class="stat-card tone-coral"><span class="stat-ico">${ICON.clock}</span><div class="num">${d.due_now || 0}</div><div class="lbl">📌 今日待复习</div></div>
    <div class="stat-card tone-blue"><span class="stat-ico">${ICON.list}</span><div class="num">${d.total || 0}</div><div class="lbl">纳入调度错题</div></div>
    <div class="stat-card tone-violet"><span class="stat-ico">${ICON.brain}</span><div class="num">${d.avg_retention ?? 0}%</div><div class="lbl">平均记忆保持率</div></div>
    <div class="stat-card tone-green"><span class="stat-ico">${ICON.check}</span><div class="num">${d.avg_mastery ?? 0}%</div><div class="lbl">平均掌握度</div></div>`;
  renderLineBarChart($("review-forecast"), d.forecast || [], "count", "label");
  // 遗忘曲线取每 2 天一个点，避免横轴过密
  const curve = (d.curve || []).filter((_, i) => i % 2 === 0);
  renderLineBarChart($("review-curve"), curve, "retention", "label");
  if ($("review-tip")) {
    $("review-tip").textContent = d.total
      ? `共 ${d.total} 道（未掌握 ${d.unmastered ?? 0} · 已掌握 ${d.mastered ?? 0}）· 覆盖 ${d.knowledge_point_count} 个知识点`
      : "暂无错题记录";
  }
  const top = d.top || [];
  $("review-top").innerHTML = top.length ? `
    <div class="review-sec-title" style="margin-top:16px;">🔥 优先级最高的题目（算法实时排序）</div>
    ${top.map((t, i) => `
      <div class="review-top-row">
        <span class="review-rank">${i + 1}</span>
        <div class="review-top-main">
          <div class="review-top-q">${escapeHtml(String(t.question || "").slice(0, 80))}${String(t.question || "").length > 80 ? "…" : ""}</div>
          <div class="review-top-meta">
            <span class="kp-tag">${escapeHtml(t.subject || "综合")}</span>
            ${t.knowledge_point ? `<span class="kp-tag">🔖 ${escapeHtml(t.knowledge_point)}</span>` : ""}
            <span class="kp-tag priority-tag">🧠 优先级 ${t.priority}</span>
            <span class="kp-tag retention-tag">⏳ 保持率 ${t.retention}%</span>
            ${t.mastered ? '<span class="kp-tag mastered-tag">✅ 已掌握（巩固复习）</span>' : ""}
            ${t.is_due ? '<span class="kp-tag due-tag">📌 待复习</span>' : ""}
          </div>
          <div class="review-reason">💡 ${escapeHtml(t.reason || "")}</div>
        </div>
        <button class="mini-btn" onclick="openPractice(${t.id})">🔁 立即重练</button>
      </div>`).join("")}` : "";
}

async function startSmartReview() {
  const fsel = filterCascade.current();
  const body = {
    count: parseInt($("review-count").value || "5", 10),
    stage: fsel.stage,
    subject: fsel.subject,
    grade: fsel.grade,
    textbook_version: fsel.textbook,
  };
  $("quiz-title").textContent = "智能复习卷";
  $("quiz-body").innerHTML = '<div class="empty"><span class="ico">🧠</span>算法正在按遗忘曲线与知识点覆盖排卷…</div>';
  $("quiz-mask").classList.add("show");
  try {
    const data = await api("/api/review/paper", { method: "POST", jsonBody: body });
    const items = data.items || [];
    if (!items.length) {
      $("quiz-body").innerHTML =
        '<div class="empty"><span class="ico">🎉</span>当前还没有错题记录，先去批改一份作业吧～</div>';
      return;
    }
    quizState = { items, index: 0, right: 0, wrong: 0, unknown: 0, mode: "smart" };
    renderQuizQuestion();
  } catch (e) {
    $("quiz-body").innerHTML =
      `<div class="empty"><span class="ico">⚠️</span>${escapeHtml(e.message)}</div>`;
  }
}

if ($("review-btn")) $("review-btn").onclick = startSmartReview;

/* ============ 随机抽题 ============ */
let quizState = null;

if ($("quiz-btn")) $("quiz-btn").onclick = startQuiz;
if ($("quiz-close")) $("quiz-close").onclick = closeQuiz;
if ($("quiz-mask")) {
  $("quiz-mask").onclick = (e) => {
    if (e.target === $("quiz-mask")) closeQuiz();
  };
}

function closeQuiz() {
  $("quiz-mask").classList.remove("show");
  quizState = null;
}

async function startQuiz() {
  const fsel = filterCascade.current();
  const body = {
    count: parseInt($("quiz-count").value || "5", 10),
    stage: fsel.stage,
    subject: fsel.subject,
    grade: fsel.grade,
    textbook_version: fsel.textbook,
    mastered: $("f-mastered").value,
  };
  $("quiz-title").textContent = "随机抽题";
  $("quiz-body").innerHTML = '<div class="empty"><span class="ico">⏳</span>正在随机抽题…</div>';
  $("quiz-mask").classList.add("show");
  try {
    const data = await api("/api/mistakes/quiz", { method: "POST", jsonBody: body });
    const items = data.items || [];
    if (!items.length) {
      $("quiz-body").innerHTML =
        '<div class="empty"><span class="ico">📭</span>当前筛选条件下没有错题可抽，先去批改作业或放宽筛选吧～</div>';
      return;
    }
    quizState = { items, index: 0, right: 0, wrong: 0, unknown: 0, mode: "random" };
    renderQuizQuestion();
  } catch (e) {
    $("quiz-body").innerHTML =
      `<div class="empty"><span class="ico">⚠️</span>${escapeHtml(e.message)}</div>`;
  }
}

function renderQuizQuestion() {
  const s = quizState;
  if (!s) return;
  const m = s.items[s.index];
  const smart = s.mode === "smart";
  $("quiz-title").textContent = smart
    ? `智能复习卷（由易到难）· 第 ${s.index + 1} / ${s.items.length} 题`
    : `随机抽题 · 第 ${s.index + 1} / ${s.items.length} 题`;
  $("quiz-body").innerHTML = `
    <div class="quiz-meta">
      <span class="kp-tag">${escapeHtml(m.subject || "综合")}</span>
      ${m.grade ? `<span class="kp-tag">${escapeHtml(m.grade)}</span>` : ""}
      ${m.knowledge_point ? `<span class="kp-tag">🔖 ${escapeHtml(m.knowledge_point)}</span>` : ""}
      <span class="kp-tag score-tag">🎯 错题评分 ${m.mistake_score || 5}/10</span>
      ${smart && m.priority != null ? `<span class="kp-tag priority-tag">🧠 复习优先级 ${m.priority}</span>
      <span class="kp-tag retention-tag">⏳ 记忆保持率 ${m.retention}%</span>` : ""}
      ${smart && m.mastered ? '<span class="kp-tag mastered-tag">✅ 已掌握（巩固复习）</span>' : ""}
    </div>
    ${smart && m.reason ? `<div class="review-reason">💡 入选原因：${escapeHtml(m.reason)}</div>` : ""}
    <div class="practice-question">${escapeHtml(m.question)}</div>
    <div class="form-item">
      <label>我的作答</label>
      <textarea id="quiz-answer" rows="4" placeholder="写下这道题的新答案"></textarea>
    </div>
    <div id="quiz-feedback" class="practice-feedback"></div>
    <div class="row" style="margin-top:12px;">
      <button class="btn btn-primary" id="quiz-submit">提交</button>
      <button class="btn btn-ghost" id="quiz-next" style="display:none;">下一题</button>
    </div>`;
  $("quiz-submit").onclick = submitQuizAnswer;
  $("quiz-answer").focus();
}

async function submitQuizAnswer() {
  const s = quizState;
  if (!s) return;
  const m = s.items[s.index];
  const answer = $("quiz-answer").value.trim();
  if (!answer) return toast("请先写下作答", "error");
  const btn = $("quiz-submit");
  btn.disabled = true;
  btn.textContent = "AI 批改中…";
  try {
    const data = await api(`/api/mistakes/${m.id}/practice`, {
      method: "POST", jsonBody: { answer },
    });
    const r = data.result || {};
    const q = (r.questions || [])[0] || {};
    const v = data.is_correct;
    if (v === true) s.right += 1;
    else if (v === false) s.wrong += 1;
    else s.unknown += 1;
    const cls = v === true ? "" : v === false ? "wrong" : "unknown";
    const mastered = data.mastered === true;
    const badge = v === true
      ? (mastered ? "✅ 已掌握" : "✅ 原题答对")
      : v === false ? "❌ 答错" : "⚠️ 未判定";
    const badgeCls = v === true ? "right" : v === false ? "wrong" : "unknown";
    const progress = v === true
      ? (mastered
          ? "🎉 原题与同类新题均已答对，已自动标记为「已掌握」"
          : "💪 原题已通过！还需在错题本答对 1 道「🤖 同类新题」才会自动掌握")
      : (v === false ? "❌ 原题未通过，掌握进度已重置" : "");
    $("quiz-feedback").innerHTML = `
      <div class="q-card ${cls}">
        <div class="q-head"><span class="q-badge ${badgeCls}">${badge}</span></div>
        <div class="q-body">
          ${progress ? `<p><span class="label">掌握进度：</span>${progress}</p>` : ""}
          ${q.correct_answer ? `<p><span class="label">参考答案：</span>${escapeHtml(q.correct_answer)}</p>` : ""}
          ${q.analysis ? `<p><span class="label">解析：</span>${escapeHtml(q.analysis)}</p>` : ""}
          ${data.next_review_at ? `<p><span class="label">📅 下次复习（SM-2 排期）：</span>${escapeHtml(String(data.next_review_at))}（间隔 ${data.interval_days} 天）</p>` : ""}
        </div>
      </div>`;
    btn.style.display = "none";
    const next = $("quiz-next");
    next.style.display = "";
    next.textContent = s.index + 1 < s.items.length ? "下一题" : "查看结果";
    next.onclick = nextQuiz;
    refreshMistakeCount();
    loadReviewPlan();
  } catch (e) {
    toast(e.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "提交";
  }
}

function nextQuiz() {
  const s = quizState;
  if (!s) return;
  s.index += 1;
  if (s.index < s.items.length) {
    renderQuizQuestion();
    return;
  }
  renderQuizSummary();
}

function renderQuizSummary() {
  const s = quizState;
  if (!s) return;
  $("quiz-title").textContent = "抽题结果";
  $("quiz-body").innerHTML = `
    <div class="quiz-summary">
      <div class="stat-card"><div class="num">${s.items.length}</div><div class="lbl">本次抽题</div></div>
      <div class="stat-card"><div class="num" style="color:var(--success)">${s.right}</div><div class="lbl">答对</div></div>
      <div class="stat-card"><div class="num" style="color:var(--danger)">${s.wrong}</div><div class="lbl">答错</div></div>
      <div class="stat-card"><div class="num">${s.unknown}</div><div class="lbl">未判定</div></div>
    </div>
    <p class="quiz-tip">掌握规则：重练答对原题 ＋ 答对 1 道「🤖 同类新题」，两项都通过才会由系统自动标记为「已掌握」，不能手动标记；答错的题目可以再抽一轮巩固。</p>
    <div class="row" style="margin-top:12px;">
      <button class="btn btn-primary" id="quiz-again">再抽一轮</button>
      <button class="btn btn-ghost" id="quiz-done">完成</button>
    </div>`;
  $("quiz-again").onclick = s.mode === "smart" ? startSmartReview : startQuiz;
  $("quiz-done").onclick = () => {
    closeQuiz();
    loadMistakes();
  };
  loadMistakes();
  refreshMistakeCount();
  loadReviewPlan();
}

/* ============ AI 同类新题 ============ */
let aiQuestion = null;

if ($("aiq-close")) $("aiq-close").onclick = closeAiQuestion;
if ($("aiq-mask")) {
  $("aiq-mask").onclick = (e) => {
    if (e.target === $("aiq-mask")) closeAiQuestion();
  };
}

function closeAiQuestion() {
  $("aiq-mask").classList.remove("show");
  aiQuestion = null;
}

function _aiqLoading() {
  $("aiq-title").textContent = "AI 同类新题";
  $("aiq-body").innerHTML =
    '<div class="empty"><span class="ico">⏳</span>AI 正在生成同类型新题…</div>';
  $("aiq-mask").classList.add("show");
}

function _aiqError(e, retry) {
  $("aiq-body").innerHTML = `
    <div class="empty"><span class="ico">⚠️</span>${escapeHtml(e.message)}</div>
    <div class="row" style="margin-top:12px;">
      <button class="btn btn-ghost" id="aiq-retry">重试</button>
    </div>`;
  if ($("aiq-retry")) $("aiq-retry").onclick = retry;
}

/* 错题本入口：基于某道错题出题 */
async function openAiQuestion(id) {
  const m = mistakeCache.find((x) => x.id === id);
  if (!m) return toast("错题不存在", "error");
  _aiqLoading();
  try {
    const data = await api(`/api/mistakes/${id}/generate`, {
      method: "POST", jsonBody: {},
    });
    aiQuestion = {
      mistakeId: id,
      sourceQuestion: m.question,
      subject: m.subject || "综合",
      meta: {
        grade: m.grade || "", stage: m.stage || "",
        textbook_version: m.textbook_version || "", region: m.region || "",
      },
      question: data.question,
      knowledge_point: data.knowledge_point,
      regenerate: () => openAiQuestion(id),
    };
    renderAiQuestion();
  } catch (e) {
    _aiqError(e, () => openAiQuestion(id));
  }
}

/* 批改结果页入口：基于本次批改的某道题出题 */
async function openAiQuestionFromResult(index) {
  const q = lastGradeQuestions[index];
  if (!q || !q.question) return toast("题目不存在", "error");
  const meta = lastGradeMeta || {};
  _aiqLoading();
  try {
    const data = await api("/api/homework/generate", {
      method: "POST",
      jsonBody: {
        question: q.question,
        knowledge_point: q.knowledge_point || "",
        error_reason: q.error_reason || "",
        correct_answer: q.correct_answer || "",
        analysis: q.analysis || "",
        subject: meta.subject, grade: meta.grade, stage: meta.stage,
        textbook_version: meta.textbook_version, region: meta.region,
      },
    });
    aiQuestion = {
      mistakeId: null,
      sourceQuestion: q.question,
      subject: meta.subject || "综合",
      meta,
      question: data.question,
      knowledge_point: data.knowledge_point,
      regenerate: () => openAiQuestionFromResult(index),
    };
    renderAiQuestion();
  } catch (e) {
    _aiqError(e, () => openAiQuestionFromResult(index));
  }
}

function renderAiQuestion() {
  const a = aiQuestion;
  if (!a) return;
  $("aiq-title").textContent = "AI 同类新题";
  $("aiq-body").innerHTML = `
    <p class="quiz-tip">根据${a.mistakeId ? "你的错题" : "本道题"}「${escapeHtml(a.sourceQuestion)}」生成，考查同一知识点：</p>
    <div class="quiz-meta">
      <span class="kp-tag">${escapeHtml(a.subject || "综合")}</span>
      ${a.knowledge_point ? `<span class="kp-tag">🔖 ${escapeHtml(a.knowledge_point)}</span>` : ""}
      <span class="kp-tag">🤖 AI 出题</span>
    </div>
    <div class="practice-question">${escapeHtml(a.question)}</div>
    <div class="form-item">
      <label>我的作答</label>
      <textarea id="aiq-answer" rows="4" placeholder="写下你的答案"></textarea>
    </div>
    <div id="aiq-feedback" class="practice-feedback"></div>
    <div class="row" style="margin-top:12px;">
      <button class="btn btn-primary" id="aiq-submit">提交</button>
      <button class="btn btn-ghost" id="aiq-again" style="display:none;">再来一道</button>
    </div>`;
  $("aiq-submit").onclick = submitAiAnswer;
  $("aiq-answer").focus();
}

async function submitAiAnswer() {
  const a = aiQuestion;
  if (!a) return;
  const answer = $("aiq-answer").value.trim();
  if (!answer) return toast("请先写下作答", "error");
  const btn = $("aiq-submit");
  btn.disabled = true;
  btn.textContent = "AI 批改中…";
  try {
    const url = a.mistakeId
      ? `/api/mistakes/${a.mistakeId}/check-generated`
      : "/api/homework/check-generated";
    const body = a.mistakeId
      ? { question: a.question, answer }
      : {
          question: a.question, answer,
          subject: a.subject, grade: a.meta.grade, stage: a.meta.stage,
          textbook_version: a.meta.textbook_version, region: a.meta.region,
        };
    const data = await api(url, { method: "POST", jsonBody: body });
    const r = data.result || {};
    const q = (r.questions || [])[0] || {};
    const v = data.is_correct;
    const fromMistake = !!a.mistakeId;
    const mastered = fromMistake && data.mastered === true;
    const cls = v === true ? "" : v === false ? "wrong" : "unknown";
    let badge;
    if (v === true) {
      if (!fromMistake) badge = "✅ 答对";
      else badge = mastered ? "✅ 已掌握" : "✅ 同类新题答对";
    } else if (v === false) {
      badge = data.added_to_mistakes ? "❌ 答错 · 已加入错题本" : "❌ 还需练习";
    } else {
      badge = "⚠️ 未判定";
    }
    const badgeCls = v === true ? "right" : v === false ? "wrong" : "unknown";
    const mistakeScore = data.mistake_score || q.mistake_score || 5;
    let masteryLine = "";
    if (fromMistake && v === true) {
      masteryLine = mastered
        ? "🎉 原题与同类新题均已答对，已自动标记为「已掌握」"
        : `💪 同类新题已通过！掌握进度：答对原题 ${data.passed_original ? "✅" : "⬜"} ＋ 答对 1 道同类新题 ${data.passed_similar ? "✅" : "⬜"}，再用「🔁 重练」答对原题即可自动标记「已掌握」`;
    } else if (fromMistake && v === false) {
      masteryLine = "❌ 同类新题答错：掌握进度已重置，需重新答对原题与 1 道同类新题才会自动标记「已掌握」";
    }
    $("aiq-feedback").innerHTML = `
      <div class="q-card ${cls}">
        <div class="q-head"><span class="q-badge ${badgeCls}">${badge}</span></div>
        <div class="q-body">
          ${masteryLine ? `<p class="mastery-progress">${escapeHtml(masteryLine)}</p>` : ""}
          ${v === false ? `<p><span class="label">🎯 错题评分：</span>${escapeHtml(String(mistakeScore))}/10（${data.added_to_mistakes ? "已自动加入错题本" : "未加入"}）</p>` : ""}
          ${q.correct_answer ? `<p><span class="label">参考答案：</span>${escapeHtml(q.correct_answer)}</p>` : ""}
          ${q.analysis ? `<p><span class="label">解析：</span>${escapeHtml(q.analysis)}</p>` : ""}
          ${q.error_reason ? `<p><span class="label">错误原因：</span>${escapeHtml(q.error_reason)}</p>` : ""}
        </div>
      </div>`;
    if (v === true) {
      if (!fromMistake) toast("答对了，这个知识点掌握得不错", "success");
      else if (mastered) toast("恭喜，原题与同类新题均已答对，已自动标记为已掌握", "success");
      else toast("同类新题答对了！再答对原错题即可自动掌握", "success");
    } else if (v === false && data.added_to_mistakes) {
      toast(`答错了，已自动加入错题本（错题评分 ${mistakeScore}/10）`, "error");
    }
    if (fromMistake || (v === false && data.added_to_mistakes)) {
      if (typeof loadMistakes === "function") loadMistakes();
      refreshMistakeCount();
      if (typeof loadReviewPlan === "function") loadReviewPlan();
    }
    btn.style.display = "none";
    $("aiq-again").style.display = "";
    $("aiq-again").onclick = a.regenerate;
  } catch (e) {
    toast(e.message, "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "提交";
  }
}

/* ============ 数据看板（管理员） ============ */
function _smoothPath(points) {
  if (!points.length) return "";
  if (points.length === 1) return `M ${points[0].x} ${points[0].y}`;
  let d = `M ${points[0].x} ${points[0].y}`;
  for (let i = 0; i < points.length - 1; i++) {
    const p0 = points[i - 1] || points[i];
    const p1 = points[i];
    const p2 = points[i + 1];
    const p3 = points[i + 2] || p2;
    const cp1x = p1.x + (p2.x - p0.x) / 6;
    const cp1y = p1.y + (p2.y - p0.y) / 6;
    const cp2x = p2.x - (p3.x - p1.x) / 6;
    const cp2y = p2.y - (p3.y - p1.y) / 6;
    d += ` C ${cp1x} ${cp1y}, ${cp2x} ${cp2y}, ${p2.x} ${p2.y}`;
  }
  return d;
}

function renderLineBarChart(el, items, countKey, labelKey) {
  if (!items || !items.length) {
    el.innerHTML = '<div class="empty" style="padding:20px 0;"><span class="ico">📊</span>暂无数据</div>';
    return;
  }
  const W = 720;
  const H = 260;
  const padL = 32;
  const padR = 20;
  const padT = 30;
  const padB = 44;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;
  const max = Math.max(...items.map((i) => Number(i[countKey]) || 0)) || 1;
  const step = plotW / items.length;
  const barW = Math.min(30, step * 0.5);
  const pts = items.map((i, idx) => {
    const v = Number(i[countKey]) || 0;
    return {
      x: padL + step * idx + step / 2,
      y: padT + plotH - (v / max) * plotH,
      v,
      label: i[labelKey],
    };
  });
  const bars = pts.map((p) =>
    `<rect x="${p.x - barW / 2}" y="${p.y}" width="${barW}" height="${H - padB - p.y}" rx="6" fill="url(#barGrad)"/>`
  ).join("");
  const lineD = _smoothPath(pts);
  const areaD = lineD + ` L ${pts[pts.length - 1].x} ${H - padB} L ${pts[0].x} ${H - padB} Z`;
  const dots = pts.map((p) =>
    `<circle cx="${p.x}" cy="${p.y}" r="4.5" fill="#fff" stroke="#4a5be6" stroke-width="2.5"><title>${escapeHtml(String(p.label ?? ""))}：${p.v}</title></circle>`
  ).join("");
  const labels = pts.map((p) =>
    `<text x="${p.x}" y="${H - padB + 22}" text-anchor="middle" font-size="12" fill="#667085">${escapeHtml(String(p.label ?? "-"))}</text>`
  ).join("");
  el.innerHTML = `
    <svg class="chart-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet" role="img" aria-label="近 7 天批改量柱状折线图">
      <defs>
        <linearGradient id="barGrad" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="#6d7dff"/>
          <stop offset="100%" stop-color="#dfe3ff"/>
        </linearGradient>
      </defs>
      ${bars}
      <path d="${areaD}" fill="#4a5be6" opacity="0.07"/>
      <path d="${lineD}" fill="none" stroke="#4a5be6" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/>
      ${dots}
      ${labels}
    </svg>`;
}

const PIE_COLORS = ["#4a5be6", "#12a66a", "#ff8a4c", "#7c5cff", "#f5b942", "#2bb3c0", "#e5646c", "#94a3b8"];

function renderPieChart(el, items, labelKey, valueKey) {
  if (!items || !items.length) {
    el.innerHTML = '<div class="empty" style="padding:20px 0;"><span class="ico">🥧</span>暂无数据</div>';
    return;
  }
  const total = items.reduce((s, i) => s + (Number(i[valueKey]) || 0), 0) || 1;
  let acc = 0;
  const stops = items.map((i, idx) => {
    const start = acc;
    acc += (Number(i[valueKey]) || 0) / total * 100;
    const color = PIE_COLORS[idx % PIE_COLORS.length];
    return `${color} ${start}% ${acc}%`;
  });
  const legend = items.map((i, idx) => {
    const pct = Math.round((Number(i[valueKey]) || 0) / total * 1000) / 10;
    const color = PIE_COLORS[idx % PIE_COLORS.length];
    return `<div class="legend-item">
      <span class="legend-dot" style="background:${color}"></span>
      <span class="legend-label">${escapeHtml(String(i[labelKey] ?? "-"))}</span>
      <span class="legend-value">${i[valueKey]}（${pct}%）</span>
    </div>`;
  }).join("");
  el.innerHTML = `
    <div class="pie-wrap">
      <div class="pie" style="background: conic-gradient(${stops.join(",")});"></div>
      <div class="legend">${legend}</div>
    </div>`;
}

async function loadDashboard() {
  try {
    const d = await api("/api/stats/dashboard");
    $("dash-cards").innerHTML = `
      <div class="stat-card tone-blue"><span class="stat-ico">${ICON.users}</span><div class="num">${d.user_count}</div><div class="lbl">注册用户</div></div>
      <div class="stat-card tone-violet"><span class="stat-ico">${ICON.list}</span><div class="num">${d.record_count}</div><div class="lbl">批改记录</div></div>
      <div class="stat-card tone-coral"><span class="stat-ico">${ICON.bookX}</span><div class="num">${d.mistake_count}</div><div class="lbl">错题总数</div></div>
      <div class="stat-card tone-green"><span class="stat-ico">${ICON.check}</span><div class="num">${d.mastery_rate}%</div><div class="lbl">掌握率</div></div>
      <div class="stat-card tone-amber"><span class="stat-ico">${ICON.star}</span><div class="num">${d.avg_score ?? "-"}</div><div class="lbl">平均得分</div></div>
      <div class="stat-card tone-teal"><span class="stat-ico">${ICON.database}</span><div class="num">${d.knowledge_doc_count}</div><div class="lbl">知识库资料</div></div>`;
    renderLineBarChart($("dash-recent"), d.recent_7d, "count", "date");
    renderPieChart($("dash-record-subjects"), d.record_subjects, "subject", "count");
    renderPieChart($("dash-mistake-subjects"), d.mistake_subjects, "subject", "count");
  } catch (e) {
    toast(e.message, "error");
  }
}

initKnowledgeFilter();
