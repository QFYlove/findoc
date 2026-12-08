// findoc 前端：原生 JS，无构建步骤。所有来自网页和文档的文字都用 textContent 写入，不拼 HTML。

const $ = (sel, root = document) => root.querySelector(sel);
const view = $("#view");
const banner = $("#banner");

const STEP_OF = {
  created: 1, discovered: 1, documents_selected: 1,
  parsed: 2, schema_proposed: 2, schema_confirmed: 2,
  needs_review: 3, reviewed: 3, reported: 4,
};
const JOB_TEXT = {
  discover: "正在查找文档", parse: "正在下载并解析文档", propose: "AI 正在阅读文档并提议字段",
  extract: "AI 正在提取数据", report: "正在生成报告",
};
const TYPE_TEXT = { money: "金额", number: "数值", percent: "百分比", date: "日期", text: "文本", enum: "枚举" };
const MONEY_UNITS = ["元", "千元", "万元", "百万元", "千万元", "亿元"];
const ACTION_TEXT = { accept: "已确认", edit: "已修改", discard: "已作废" };
const ACTOR_TEXT = { human: "人工", agent: "Agent", auto: "自动" };

let runId = location.hash.slice(1) || null;
let current = null; // 最近一次 status 信封
let viewStep = null; // 用户点击步骤栏查看的已完成步骤

// ---------- DOM ----------

function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === false || v == null) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "value") el.value = v;
    else if (k === "checked" || k === "disabled" || k === "hidden" || k === "selected") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c == null || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

function render(...nodes) {
  view.replaceChildren(...nodes);
  window.scrollTo({ top: 0 });
}

function showBanner(err, warn = false) {
  if (!err) { banner.hidden = true; return; }
  banner.className = warn ? "banner warn" : "banner";
  banner.replaceChildren(
    h("div", {}, typeof err === "string" ? err : err.message),
    err.suggestion ? h("div", { class: "hint" }, err.suggestion) : null,
  );
  banner.hidden = false;
}

function fmt(v, digits = 2) {
  if (v == null) return "—";
  if (typeof v !== "number") return String(v);
  return v.toLocaleString("zh-CN", { maximumFractionDigits: digits });
}

// ---------- API ----------

async function api(method, path, body) {
  const opts = { method, headers: {} };
  if (body instanceof FormData) opts.body = body;
  else if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(`/api${path}`, opts);
  if (!res.ok) {
    let msg = `请求失败（HTTP ${res.status}）`;
    try { msg = (await res.json()).detail || msg; } catch {}
    throw { message: msg };
  }
  return res.json();
}

const runApi = (method, sub = "", body) => api(method, `/runs/${runId}${sub}`, body);

// 执行一步；后台任务会轮询到结束。返回 true 表示成功
async function act(promise) {
  showBanner(null);
  let env;
  try { env = await promise; } catch (e) { showBanner(e); return false; }
  if (!env.ok) { showBanner(env.error); return false; }
  if (env.data && env.data.job === "started") return await waitJob();
  if (env.warnings?.length) showBanner(env.warnings.join("；"), true);
  return true;
}

async function waitJob() {
  for (;;) {
    const env = await runApi("GET");
    const job = env.data.job;
    current = env;
    if (!job || job.status !== "running") {
      if (job?.status === "failed") { showBanner(job.error); return false; }
      if (job?.warnings?.length) showBanner(job.warnings.join("；"), true);
      return true;
    }
    renderBusy(job.message || JOB_TEXT[job.step] || "处理中", env.data.documents);
    await new Promise((r) => setTimeout(r, 1200));
  }
}

function renderBusy(text, documents = []) {
  updateRail(current?.state, true);
  const node = $("#tpl-busy").content.cloneNode(true);
  $(".busy-text", node).textContent = text;
  const lines = (documents || []).map((d) => h("div", { class: "docline" },
    h("span", { class: `dot ${d.status === "parsed" ? "ok" : d.status === "failed" ? "err" : ""}` }),
    h("span", { class: "t" }, d.label || d.title),
    h("span", { class: "s" }, d.pages ? `${d.pages} 页` : { pending: "等待", downloaded: "已下载", failed: "失败" }[d.status] || ""),
  ));
  view.replaceChildren(node, ...lines);
}

// ---------- 路由 ----------

async function refresh() {
  if (!runId) { updateRail(null); return renderStart(); }
  let env;
  try { env = await runApi("GET"); } catch (e) {
    runId = null; history.replaceState(null, "", "/");
    showBanner(e);
    return renderStart();
  }
  if (!env.ok) { runId = null; history.replaceState(null, "", "/"); showBanner(env.error); return renderStart(); }
  current = env;
  if (env.data.job?.status === "running") { await waitJob(); return refresh(); }
  if (env.data.job?.status === "failed" && banner.hidden) showBanner(env.data.job.error);

  const step = viewStep || STEP_OF[env.state] || 1;
  updateRail(env.state);
  const s = env.state;
  if (step === 1) {
    if (s === "created") return renderStart();
    return renderCandidates();
  }
  if (step === 2) return renderSchema();
  if (step === 3) return renderReview();
  return renderReport();
}

function updateRail(state, busy = false) {
  const reached = state ? STEP_OF[state] : 1;
  const showing = viewStep || reached;
  for (const li of document.querySelectorAll("#steps li")) {
    const n = Number(li.dataset.step);
    li.className = [
      n === showing ? "active" : "",
      n < reached || state === "reported" ? "done" : "",
      !busy && n <= reached && n !== showing ? "clickable" : "",
    ].join(" ");
  }
  $("#run-id").textContent = runId || "";
  $("#restart").hidden = !runId;
}

$("#steps").addEventListener("click", (e) => {
  const li = e.target.closest("li.clickable");
  if (!li) return;
  const n = Number(li.dataset.step);
  viewStep = n === STEP_OF[current?.state] ? null : n;
  showBanner(null);
  refresh();
});

$("#restart").addEventListener("click", () => {
  runId = null; viewStep = null; current = null;
  history.replaceState(null, "", "/");
  showBanner(null);
  refresh();
});

function goto(id) {
  runId = id;
  viewStep = null;
  history.replaceState(null, "", `#${id}`);
}

// ---------- 01 找文档 ----------

function renderStart() {
  const goal = h("input", { type: "text", placeholder: "例如：对比三家银行 2025 年的营业收入、净利润和不良率（可不填）" });
  const urls = h("textarea", { placeholder: "https://www.example.com/investor/reports/\n一行一个，可以是文档直链、公告列表页或官网首页", rows: 4 });
  const find = h("button", {
    onclick: async () => {
      const list = urls.value.split(/\s+/).filter(Boolean);
      if (!list.length) return showBanner("请至少填写一个链接");
      find.disabled = true;
      const env = await api("POST", "/runs", { goal: goal.value });
      goto(env.run_id);
      renderBusy(JOB_TEXT.discover);
      await act(runApi("POST", "/discover", { urls: list }));
      refresh();
    },
  }, "查找文档");

  const fileInput = h("input", { type: "file", multiple: true, accept: ".pdf,.docx,.md,.markdown" });
  const drop = h("label", { class: "drop" }, fileInput, "拖入或点击选择本地文档（PDF / Word / Markdown，最多 3 份）");
  const upload = async (files) => {
    if (!files.length) return;
    if (files.length > 3) return showBanner("一次最多 3 份文档");
    const env = await api("POST", "/runs", { goal: goal.value });
    goto(env.run_id);
    const form = new FormData();
    for (const f of files) form.append("files", f);
    renderBusy("正在上传");
    if (await act(runApi("POST", "/upload", form))) await act(runApi("POST", "/parse"));
    refresh();
  };
  fileInput.addEventListener("change", () => upload([...fileInput.files]));
  drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
  drop.addEventListener("dragleave", () => drop.classList.remove("over"));
  drop.addEventListener("drop", (e) => { e.preventDefault(); drop.classList.remove("over"); upload([...e.dataTransfer.files]); });

  render(
    h("div", { class: "kicker" }, "Step 01"),
    h("h1", {}, "从一个链接开始"),
    h("p", { class: "lede" }, "给出金融机构官网上的任意页面，findoc 会找到其中的定期报告、公告和说明书，并推荐最值得对比的三份。"),
    h("label", { class: "field" }, h("span", {}, "目标"), goal),
    h("label", { class: "field" }, h("span", {}, "链接"), urls),
    h("div", { class: "actions" }, find),
    h("div", { class: "or" }, "或者"),
    drop,
  );
  goal.focus();
}

async function renderCandidates() {
  const s = current.state;
  if (s !== "discovered") return renderSelected();

  const env = await runApi("GET", "/candidates");
  if (!env.ok) return showBanner(env.error);
  const all = env.data.candidates;
  all.sort((a, b) => (b.recommended - a.recommended));
  const chosen = new Set(all.filter((c) => c.recommended).map((c) => c.id));
  let showAll = all.length <= 12;

  const go = h("button", {
    onclick: async () => {
      go.disabled = true;
      if (!(await act(runApi("POST", "/select", { ids: [...chosen] })))) { go.disabled = false; return; }
      renderBusy(JOB_TEXT.parse);
      await act(runApi("POST", "/parse"));
      viewStep = null;
      refresh();
    },
  });
  const list = h("div", { class: "list" });

  function draw() {
    go.textContent = chosen.size ? `解析这 ${chosen.size} 份` : "请选择文档";
    go.disabled = chosen.size === 0;
    const rows = (showAll ? all : all.slice(0, 12)).map((c) => {
      const off = c.type === "doc" || (!chosen.has(c.id) && chosen.size >= 3);
      const box = h("input", { type: "checkbox", checked: chosen.has(c.id), disabled: off });
      const row = h("label", { class: `cand${off ? " disabled" : ""}` },
        box,
        h("div", {},
          h("div", { class: "title" }, c.title),
          c.recommended && c.reason ? h("div", { class: "reason" }, c.reason) : null,
          c.context && c.context !== c.title ? h("div", { class: "muted", style: "font-size:12px" }, c.context.slice(0, 80)) : null,
        ),
        h("div", { class: "meta" }, c.type === "doc" ? "doc · 不支持" : c.type),
      );
      box.addEventListener("change", () => { box.checked ? chosen.add(c.id) : chosen.delete(c.id); draw(); });
      return row;
    });
    const more = showAll ? null : h("div", { class: "more" },
      h("button", { class: "link", onclick: () => { showAll = true; draw(); } }, `显示全部 ${all.length} 份`));
    list.replaceChildren(...rows, more || "");
  }
  draw();

  render(
    h("div", { class: "kicker" }, "Step 01"),
    h("h1", {}, `找到 ${all.length} 份文档`),
    h("p", { class: "lede" }, chosen.size ? "已勾选 AI 推荐的文档。可以调整，最多 3 份。" : "AI 没有找到与目标匹配的文档，请手动选择，或换一个链接。"),
    list,
    h("div", { class: "actions" }, go, h("span", { class: "spacer" }),
      h("button", { class: "link", onclick: () => $("#restart").click() }, "换一个链接")),
  );
}

function renderSelected() {
  const docs = current.data.documents;
  const pending = current.state === "documents_selected";
  render(
    h("div", { class: "kicker" }, "Step 01"),
    h("h1", {}, "已选择的文档"),
    h("p", { class: "lede" }, current.data.goal ? `目标：${current.data.goal}` : "未填写目标"),
    h("div", { class: "list" }, docs.map((d) => h("div", { class: "docline" },
      h("span", { class: `dot ${d.status === "parsed" ? "ok" : d.status === "failed" ? "err" : ""}` }),
      h("span", { class: "t" }, d.label || d.title),
      h("span", { class: "s" }, d.error ? d.error.message : d.pages ? `${d.pages} 页` : ""),
    ))),
    pending ? h("div", { class: "actions" }, h("button", {
      onclick: async () => { renderBusy(JOB_TEXT.parse); await act(runApi("POST", "/parse")); refresh(); },
    }, "开始解析")) : null,
  );
}

// ---------- 02 定字段 ----------

async function renderSchema() {
  const env = await runApi("GET", "/schema");
  if (!env.ok) {
    return render(
      h("div", { class: "kicker" }, "Step 02"),
      h("h1", {}, "字段方案"),
      h("p", { class: "lede" }, "文档已解析，还没有字段方案。"),
      h("div", { class: "actions" }, h("button", {
        onclick: async () => { renderBusy(JOB_TEXT.propose); await act(runApi("POST", "/schema/propose")); refresh(); },
      }, "让 AI 提议字段")),
    );
  }
  const schema = structuredClone(env.data);
  const confirmed = !["parsed", "schema_proposed"].includes(current.state);
  let seq = 1;
  const tbody = h("tbody");
  const rulesBox = h("div", { class: "rules" });

  function unitControl(f) {
    if (f.type === "money") {
      if (!MONEY_UNITS.includes(f.unit)) f.unit = "亿元";
      return h("select", { onchange: (e) => (f.unit = e.target.value) },
        MONEY_UNITS.map((u) => h("option", { value: u, selected: u === f.unit }, u)));
    }
    if (f.type === "percent") { f.unit = "%"; return h("span", { class: "muted" }, "%"); }
    return h("input", { type: "text", value: f.unit || "", placeholder: "—", oninput: (e) => (f.unit = e.target.value) });
  }

  function draw() {
    tbody.replaceChildren(...schema.fields.map((f, i) => {
      const unitCell = h("td", { style: "width:90px" }, unitControl(f));
      return h("tr", {},
        h("td", { style: "width:22%" }, h("input", { type: "text", value: f.name, oninput: (e) => (f.name = e.target.value) })),
        h("td", { style: "width:90px" }, h("select", {
          onchange: (e) => { f.type = e.target.value; unitCell.replaceChildren(unitControl(f)); },
        }, Object.entries(TYPE_TEXT).map(([k, v]) => h("option", { value: k, selected: k === f.type }, v)))),
        unitCell,
        h("td", { class: "desc" }, h("input", { type: "text", value: f.description || "", placeholder: "口径说明",
          oninput: (e) => (f.description = e.target.value) })),
        h("td", { style: "width:44px; text-align:center" }, h("input", { type: "checkbox", checked: f.required,
          title: "必填", onchange: (e) => (f.required = e.target.checked) })),
        h("td", { class: "x" }, h("button", { title: "删除", onclick: () => {
          schema.fields.splice(i, 1);
          schema.rules = schema.rules.filter((r) => !new RegExp(`\\b${f.key}\\b`).test(r.expr));
          draw();
        } }, "×")),
      );
    }));
    const names = Object.fromEntries(schema.fields.map((f) => [f.key, f.name]));
    rulesBox.replaceChildren(...(schema.rules.length ? [h("div", { class: "muted", style: "margin-bottom:6px" }, "勾稽规则")] : []),
      ...schema.rules.map((r, i) => h("div", {},
        h("code", {}, r.expr.replace(/[a-z][a-z0-9_]*/g, (k) => names[k] || k)), " ",
        h("button", { class: "link", onclick: () => { schema.rules.splice(i, 1); draw(); } }, "删除"))));
  }
  draw();

  const add = h("button", { class: "ghost", onclick: () => {
    let key;
    do { key = `field_${seq++}`; } while (schema.fields.some((f) => f.key === key));
    schema.fields.push({ key, name: "", type: "money", unit: "亿元", aliases: [], description: "", required: true, options: [] });
    draw();
    tbody.lastElementChild.querySelector("input").focus();
  } }, "添加字段");

  const go = h("button", { onclick: async () => {
    schema.fields = schema.fields.filter((f) => f.name.trim());
    if (!schema.fields.length) return showBanner("至少保留一个字段");
    go.disabled = true;
    renderBusy(JOB_TEXT.extract, current.data.documents);
    await act(runApi("PUT", "/schema", schema));
    viewStep = null;
    refresh();
  } }, confirmed ? "按修改后的字段重新提取" : "确认并提取");

  if (!schema.consistent) showBanner({ message: "这几份文档的类型不一致", suggestion: schema.note }, true);
  render(
    h("div", { class: "kicker" }, "Step 02"),
    h("h1", {}, "要提取哪些数据"),
    h("p", { class: "lede" }, h("span", { class: "doctype" }, schema.doc_type), schema.consistent && schema.note ? h("br") : null,
      schema.consistent && schema.note ? h("span", { style: "font-size:13px" }, schema.note) : null),
    h("table", {},
      h("thead", {}, h("tr", {}, ["字段", "类型", "单位", "口径", "必填", ""].map((t) => h("th", {}, t)))),
      tbody),
    rulesBox,
    h("div", { class: "actions" }, add, h("span", { class: "spacer" }), go),
  );
}

// ---------- 03 复核 ----------

let activeIssue = null;

async function renderReview() {
  const env = await runApi("GET", "/issues");
  if (!env.ok) return showBanner(env.error);
  const issues = env.data.issues;
  const c = env.data.counts;
  const order = (i) => (i.resolution ? 2 : i.level === "error" ? 0 : 1);
  issues.sort((a, b) => order(a) - order(b));
  if (!issues.find((i) => i.id === activeIssue)) activeIssue = issues.find((i) => !i.resolution)?.id || issues[0]?.id;

  const canReport = ["reviewed", "reported"].includes(current.state);
  const reportBtn = h("button", { disabled: !canReport, onclick: async () => {
    renderBusy(JOB_TEXT.report);
    await act(runApi("POST", "/report"));
    viewStep = null;
    refresh();
  } }, current.state === "reported" ? "重新生成报告" : "生成报告");
  const acceptAll = c.warning ? h("button", { class: "ghost", onclick: async () => {
    if (await act(runApi("POST", "/issues/accept-warnings"))) refresh();
  } }, `确认全部 ${c.warning} 个警告`) : null;

  const head = [
    h("div", { class: "kicker" }, "Step 03"),
    h("h1", {}, issues.length ? "核对有疑问的数据" : "数据全部通过校验"),
    h("p", { class: "lede" }, `提取 ${env.data.found}/${env.data.records} 项。`,
      issues.length ? "每条数据都核对过原文引用。下面列出的是需要人确认的地方，错误必须处理后才能生成报告。" : ""),
  ];
  if (!issues.length) return render(...head, h("div", { class: "actions" }, reportBtn));

  const list = h("div", { class: "issues" }, issues.map((i) => h("div", {
    class: `issue${i.id === activeIssue ? " active" : ""}${i.resolution ? " resolved" : ""}`,
    onclick: () => { activeIssue = i.id; renderReview(); },
  },
    h("div", { class: "head" },
      h("span", { class: `dot ${i.resolution ? "ok" : i.level === "error" ? "err" : "warn"}` }),
      i.record ? i.record.name : "勾稽关系", h("span", { class: "muted" }, ` · ${i.document}`)),
    h("div", { class: "msg" }, i.resolution
      ? `${ACTION_TEXT[i.resolution.action]}（${ACTOR_TEXT[i.resolution.by] || i.resolution.by}）`
      : i.message),
  )));

  const issue = issues.find((i) => i.id === activeIssue);
  render(
    ...head,
    h("div", { class: "counts" },
      h("span", { class: "dot err" }), `错误 ${c.error}　`,
      h("span", { class: "dot warn" }), `警告 ${c.warning}　`,
      h("span", { class: "dot ok" }), `已处理 ${c.resolved}`),
    h("div", { class: "review" }, list, issueDetail(issue)),
    h("div", { class: "actions" }, acceptAll, h("span", { class: "spacer" }), reportBtn),
  );
}

function highlight(text, needles) {
  // 在原文片段中标出数值，用 DOM 节点拼接，不使用 innerHTML
  const parts = needles.filter((n) => n && n.length >= 2).map((n) => n.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  if (!parts.length) return [text];
  const re = new RegExp(`(${parts.join("|")})`, "g");
  return text.split(re).map((seg, i) => (i % 2 ? h("mark", {}, seg) : seg));
}

function issueDetail(i) {
  if (!i) return h("div");
  const r = i.record;
  const excerpt = h("div", { class: "excerpt" }, ...highlight(i.context || r?.quote || "（没有可对照的原文）", [r?.raw_value]));
  const note = h("input", { type: "text", class: "note", placeholder: "处理理由（可选）" });
  const value = h("input", { type: "text", placeholder: r ? `新值（${r.unit || "无单位"}）` : "" });
  const send = async (action, v) => {
    if (await act(runApi("PATCH", `/issues/${i.id}`, { action, value: v, note: note.value }))) refresh();
  };

  return h("div", { class: "detail" },
    h("div", { class: "muted" }, i.document, r?.page ? ` · 第 ${r.page} 页` : ""),
    h("h2", { style: "margin-top:4px" }, r ? r.name : "勾稽关系"),
    r ? h("div", { class: "value-big" }, r.status === "discarded" ? "已作废" : fmt(r.value), h("small", {}, r.unit)) : null,
    h("p", { style: `color:${i.level === "error" ? "var(--red)" : "var(--amber)"}` }, i.message),
    i.suggestion ? h("p", { class: "muted", style: "font-size:13px" }, i.suggestion) : null,
    excerpt,
    r?.page ? h("button", { class: "link", onclick: async (e) => {
      const p = await api("GET", `/runs/${runId}/pages/${i.doc_id}/${r.page}`);
      excerpt.replaceChildren(...highlight(p.text, [r.raw_value]));
      excerpt.style.maxHeight = "480px";
      e.target.remove();
    } }, "查看整页原文") : null,
    r ? h("dl", { class: "kv", style: "margin-top:16px" },
      h("dt", {}, "原始值"), h("dd", { class: "num-cell" }, r.raw_value ?? "—",
        r.source_unit && !String(r.raw_value ?? "").includes(r.source_unit) ? ` ${r.source_unit}` : ""),
      h("dt", {}, "模型引用"), h("dd", {}, r.quote || "—"),
      h("dt", {}, "置信度"), h("dd", { class: "num-cell" }, r.confidence.toFixed(2)),
    ) : null,
    i.resolution
      ? h("p", { class: "done-mark", style: "margin-top:24px" },
          `${ACTION_TEXT[i.resolution.action]} · ${ACTOR_TEXT[i.resolution.by] || i.resolution.by}`,
          i.resolution.note ? ` · ${i.resolution.note}` : "")
      : h("div", { class: "resolve" },
          note,
          h("button", { onclick: () => send("accept") }, r ? "确认原值" : "确认"),
          r ? value : null,
          r ? h("button", { class: "ghost", onclick: () => value.value.trim() ? send("edit", value.value) : value.focus() }, "修改") : null,
          r ? h("button", { class: "ghost", onclick: () => send("discard") }, "作废") : null,
        ),
  );
}

// ---------- 04 报告 ----------

const COLORS = ["#1f4d3a", "#c2a878", "#7a8b99", "#b33a2b", "#4f6d5a", "#8c6d46"];
const SVG = "http://www.w3.org/2000/svg";

function s(tag, attrs = {}, ...children) {
  const el = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  for (const c of children) el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  return el;
}

function niceMax(v) {
  if (v <= 0) return 1;
  const p = 10 ** Math.floor(Math.log10(v));
  return [1, 2, 2.5, 5, 10].map((m) => m * p).find((m) => m >= v);
}

function short(label, n = 9) {
  return label.length > n ? label.slice(0, n) + "…" : label;
}

function chartSvg(spec, analysis) {
  const table = Object.fromEntries(analysis.table.map((r) => [r.field, r]));
  const cols = analysis.columns;
  const W = 480, H = 260, L = 48, B = 40, T = 16, R = 8;
  const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, role: "img" });

  if (spec.type === "pie") {
    const vals = spec.fields.map((k) => table[k].values[spec.doc_id] || 0);
    const total = vals.reduce((a, b) => a + b, 0) || 1;
    let a0 = -Math.PI / 2;
    const cx = 130, cy = H / 2, r = 100;
    vals.forEach((v, i) => {
      const a1 = a0 + (v / total) * Math.PI * 2;
      const large = a1 - a0 > Math.PI ? 1 : 0;
      const p = (a) => `${cx + r * Math.cos(a)} ${cy + r * Math.sin(a)}`;
      svg.append(s("path", { d: `M${cx} ${cy} L${p(a0)} A${r} ${r} 0 ${large} 1 ${p(a1)} Z`, fill: COLORS[i % 6], stroke: "#f5f3ee", "stroke-width": 2 }));
      const y = 40 + i * 24;
      svg.append(s("rect", { x: 270, y: y - 9, width: 10, height: 10, fill: COLORS[i % 6] }));
      svg.append(s("text", { x: 288, y, "font-size": 12, fill: "#1a1a1a" }, `${table[spec.fields[i]].name}  ${(v / total * 100).toFixed(1)}%`));
      a0 = a1;
    });
    return svg;
  }

  const series = spec.fields.map((k) => cols.map((c) => table[k].values[c.doc_id]));
  const nums = series.flat().filter((v) => typeof v === "number");
  const max = niceMax(Math.max(0, ...nums)), min = Math.min(0, ...nums);
  const lo = min < 0 ? -niceMax(-min) : 0;
  const y = (v) => T + (H - T - B) * (1 - (v - lo) / (max - lo));
  const band = (W - L - R) / cols.length;
  const dp = max - lo <= 20 ? 2 : 0; // 小数值（如百分比）保留两位小数

  for (let i = 0; i <= 4; i++) {
    const v = lo + ((max - lo) * i) / 4, yy = y(v);
    svg.append(s("line", { x1: L, x2: W - R, y1: yy, y2: yy, stroke: i === 0 || v === 0 ? "#1a1a1a" : "#d9d6ce", "stroke-width": i === 0 || v === 0 ? 1 : 0.5 }));
    svg.append(s("text", { x: L - 6, y: yy + 4, "text-anchor": "end", "font-size": 10, fill: "#8a877f", "font-family": "SF Mono, Menlo, monospace" }, fmt(v, dp)));
  }
  cols.forEach((c, j) => {
    svg.append(s("text", { x: L + band * (j + 0.5), y: H - B + 18, "text-anchor": "middle", "font-size": 11, fill: "#4a4a48" }, short(c.short || c.label, 12)));
  });

  if (spec.type === "line") {
    series.forEach((vals, i) => {
      const pts = vals.map((v, j) => (typeof v === "number" ? [L + band * (j + 0.5), y(v)] : null)).filter(Boolean);
      svg.append(s("polyline", { points: pts.map((p) => p.join(",")).join(" "), fill: "none", stroke: COLORS[i % 6], "stroke-width": 2 }));
      pts.forEach(([px, py]) => svg.append(s("circle", { cx: px, cy: py, r: 3, fill: "#f5f3ee", stroke: COLORS[i % 6], "stroke-width": 2 })));
    });
    return svg;
  }

  const n = series.length, gap = band * 0.28, bw = (band - gap) / n;
  series.forEach((vals, i) => vals.forEach((v, j) => {
    if (typeof v !== "number") return;
    const x = L + band * j + gap / 2 + bw * i, y0 = y(Math.max(0, v)), y1 = y(Math.min(0, v));
    svg.append(s("rect", { x, y: y0, width: Math.max(bw - 2, 1), height: Math.max(y1 - y0, 0.5), fill: COLORS[i % 6] }));
    if (n <= 3) svg.append(s("text", { x: x + bw / 2 - 1, y: y0 - 4, "text-anchor": "middle", "font-size": 9, fill: "#4a4a48", "font-family": "SF Mono, Menlo, monospace" }, fmt(v, dp)));
  }));
  return svg;
}

async function renderReport() {
  const env = await runApi("GET", "/analysis");
  if (!env.ok) return showBanner(env.error);
  const a = env.data;
  const table = Object.fromEntries(a.table.map((r) => [r.field, r]));
  if (a.simulated) showBanner({ message: "模拟数据", suggestion: "当前为 fake 模式，报告中的数值没有业务意义" }, true);

  const charts = a.charts.slice(0, 3).map((c) => h("div", { class: "chart" },
    h("h3", {}, c.title, h("span", { class: "muted", style: "font-weight:400; font-size:12px" }, `　${c.unit}`)),
    chartSvg(c, a),
    c.type !== "pie" && c.fields.length > 1 ? h("div", { class: "legend" },
      c.fields.map((k, i) => h("span", {}, h("i", { style: `background:${COLORS[i % 6]}` }), table[k].name))) : null,
  ));

  render(
    h("div", { class: "kicker" }, "Step 04"),
    h("h1", {}, a.doc_type),
    h("p", { class: "lede" }, a.columns.map((c) => c.label).join("　/　")),
    h("ol", { class: "highlights" }, a.highlights.map((t) => h("li", {}, t))),
    h("p", { class: "muted", style: "font-size:12px; margin-top:8px" },
      a.highlights_source === "ai" ? "结论由 AI 生成，其中的数字均已与数据核对" : "结论按规则生成"),
    charts.length ? h("h2", {}, "图表") : null,
    h("div", { class: "charts" }, charts),
    h("div", { class: "download" },
      h("a", { href: `/api/runs/${runId}/report.xlsx`, download: "" }, h("button", {}, "下载 Excel 报告")),
      h("span", { class: "file" }, "概览 · 数据明细 · 分析 · 校验与复核 · 来源"),
      h("span", { class: "spacer", style: "flex:1" }),
      h("button", { class: "link", onclick: () => { viewStep = 3; refresh(); } }, "回到复核"),
    ),
  );
}

refresh();
