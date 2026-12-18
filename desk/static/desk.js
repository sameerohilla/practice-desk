"use strict";

const $ = (selector, container = document) => container.querySelector(selector);
const root = $("#root");
const dialog = $("#dialog");
const toast = $("#toast");
const state = { user: null, firm: null, workspace: null, documents: [], messages: [], revision: 0,
  demo: false, pending: false, auth: "signup", evidence: null, generation: 0 };
let toastTimer;
let pollBusy = false;

function escape(value) {
  return String(value ?? "").replace(/[&<>"']/g, char => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  })[char]);
}

function node(tag, attributes = {}, content = "") {
  const element = document.createElement(tag);
  for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
  element.textContent = content;
  return element;
}

const title = value => String(value).replace(/[_-]/g, " ").replace(/\b\w/g, char => char.toUpperCase());
const readable = name => name.replace(/^\d+_/, "").replace(/_/g, " ");
const activeFirm = () => state.user?.firms.find(item => item.id === state.firm);
const activeWorkspace = () => state.user?.workspaces.find(item => item.id === state.workspace);
const isAdmin = () => ["owner", "admin"].includes(activeFirm()?.role);
const path = (workspace = state.workspace) => "/api/workspaces/" + encodeURIComponent(workspace);
const docPath = (id, workspace = state.workspace) => path(workspace) + "/documents/" + encodeURIComponent(id);
const options = (items, selected) => items.map(item => '<option value="' + escape(item.id) + '"' +
  (selected === item.id ? " selected" : "") + ">" + escape(item.name) + "</option>").join("");
const brand = '<div class="brand"><span class="monogram" aria-hidden="true">PD</span><span>Practice Desk</span></div>';

async function api(url, { method = "GET", body } = {}) {
  const form = body instanceof FormData;
  const response = await fetch(url, {
    method, credentials: "same-origin",
    headers: body && !form ? { "Content-Type": "application/json" } : {},
    body: body && (form ? body : JSON.stringify(body))
  });
  if (response.status === 204) return null;
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = Array.isArray(result.detail) ? result.detail.map(item => item.msg).join(" ") : result.detail;
    throw Object.assign(new Error(detail || "The request could not be completed."), { status: response.status });
  }
  return result;
}

function notify(message) {
  toast.textContent = message;
  toast.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toast.hidden = true; }, 6500);
}

function dialogOpen(heading, html, wide = false) {
  dialog.classList.toggle("wide", wide);
  dialog.innerHTML = '<header class="dialog-head"><h2>' + escape(heading) +
    '</h2><button class="button small" type="button" data-action="close" aria-label="Close dialog">Close</button></header>' +
    '<div class="dialog-body">' + html + '</div>';
  if (!dialog.open) dialog.showModal();
}

function formError(form, message) {
  let error = $(".error-box", form);
  if (!error) {
    error = node("p", { class: "error-box", role: "alert" });
    form.prepend(error);
  }
  error.textContent = message;
}

function landing() {
  const invite = new URL(location.href).searchParams.get("invite");
  const signup = state.auth === "signup";
  root.innerHTML = '<div class="landing"><section class="landing-info">' + brand +
    '<h1>Client documents, with evidence you can open.</h1>' +
    '<p>Upload invoices, scans and agreements. Review extracted details and ask questions with citations to the original page.</p></section>' +
    '<section class="landing-panel"><p class="eyebrow">Accounting workspace</p><h2>' +
    (invite ? "Join your practice" : "Open your practice") + '</h2>' +
    '<div class="actions auth-tabs"><button class="button" aria-pressed="' + signup +
    '" data-action="auth-mode" data-id="signup">Create account</button><button class="button" aria-pressed="' +
    !signup + '" data-action="auth-mode" data-id="login">Sign in</button></div><form class="form" id="auth">' +
    (signup ? '<label>Your name<input name="name" autocomplete="name" required maxlength="100"></label>' : "") +
    '<label>Email<input name="email" type="email" autocomplete="email" required maxlength="254"></label>' +
    '<label>Password<input name="password" type="password" autocomplete="' + (signup ? "new-password" : "current-password") +
    '" required maxlength="128"' + (signup ? ' minlength="10"' : "") + '></label>' +
    (signup && !invite ? '<label>Practice name<input name="firm" autocomplete="organization" required maxlength="100"></label>' : "") +
    '<button class="button primary" type="submit">' + (signup ? "Create account" : "Sign in") + '</button></form>' +
    (state.demo && !invite ? '<hr class="divider"><div><button class="button" data-action="demo" data-id="owner">Open sample practice <span aria-hidden="true">↗</span></button>' +
    '<p class="sub">Uses fictional client documents. Upload only files that are safe to share in the demo.</p></div>' : "") +
    '</section></div>';
}

function renderShell() {
  const user = state.user;
  const firm = activeFirm();
  const workspace = activeWorkspace();
  const clients = user.workspaces.filter(item => item.firm_id === state.firm);
  const nav = clients.map(item => '<a href="/?workspace=' + encodeURIComponent(item.id) +
    '" data-action="workspace" data-id="' + escape(item.id) + '"' + (item.id === state.workspace ? ' aria-current="page"' : "") +
    '><span class="nav-icon" aria-hidden="true">▱</span>' + escape(item.name) + '</a>').join("");
  const profiles = Object.entries(user.demo_profiles).map(([id, name]) => ({ id, name }));
  const initials = user.name.trim().split(/\s+/).slice(0, 2).map(word => word[0]).join("").toUpperCase();
  root.innerHTML = '<div class="shell"><aside class="sidebar">' + brand +
    '<div><label for="firm" class="nav-caption">Active practice</label><select class="firm-select" id="firm">' +
    options(user.firms, state.firm) + '</select></div><div><p class="nav-caption">Client workspaces</p><nav class="nav" aria-label="Clients">' + nav +
    (isAdmin() ? '<button data-action="new-client"><span class="nav-icon" aria-hidden="true">＋</span>New client</button>' : "") +
    '</nav></div><div class="nav-end"><p class="nav-caption">Practice settings</p><div class="nav">' +
    (isAdmin() ? '<button data-action="team"><span class="nav-icon" aria-hidden="true">♧</span>Team &amp; access</button>' : "") +
    '<button data-action="new-firm"><span class="nav-icon" aria-hidden="true">＋</span>New practice</button></div>' +
    (profiles.length ? '<label for="profile" class="nav-caption" style="display:block;margin-top:12px">Demo session</label><select id="profile" class="firm-select">' +
      options(profiles, user.demo_profile) + '</select>' : "") +
    '<div class="account"><span class="avatar" aria-hidden="true">' + escape(initials) + '</span><div><strong>' +
    escape(user.name) + '</strong><small>' + escape(firm?.role || "") + '</small></div>' +
    '<button data-action="logout" aria-label="Sign out" title="Sign out">↪</button></div></div></aside><div class="content">' +
    '<header class="topbar"><div class="crumb"><span>' + escape(firm?.name || "Practice") +
    '</span><span aria-hidden="true">›</span><strong>' + escape(workspace?.name || "Clients") +
    '</strong></div>' + (profiles.length ? '<span class="pill processing">Synthetic demo</span>' : "") +
    '</header><section class="page" id="workspace-content"></section></div></div>';
  renderWorkspace();
}

function renderWorkspace() {
  const workspace = activeWorkspace();
  const target = $("#workspace-content");
  if (!workspace) {
    target.innerHTML = '<div class="hero"><div><p class="eyebrow">Practice workspace</p><h1>Client workspaces</h1></div></div>' +
      '<section class="panel empty"><h2>' + (isAdmin() ? "Create your first client" : "No clients assigned") +
      '</h2><p class="sub">' + (isAdmin() ? "Each client has its own documents and chat history." : "Ask a practice administrator to assign a client.") + '</p>' +
      (isAdmin() ? '<button style="margin-top:12px" class="button primary" data-action="new-client">Create client</button>' : "") + '</section>';
    return;
  }
  target.innerHTML = '<div class="hero"><div><p class="eyebrow">Client workspace</p><h1>' + escape(workspace.name) +
    '</h1><p class="sub">Review client files and ask evidence-backed questions.</p></div><div class="hero-actions">' +
    (state.user.demo_profile ? '<button class="button" data-action="samples">Sample files</button>' : "") +
    '<button class="button primary" data-action="pick">＋ Upload files</button></div></div>' +
    '<input type="file" id="files" accept=".pdf,.png,.jpeg,.jpg" multiple hidden>' +
    '<div id="stats" class="stats"></div><div class="columns">' +
    '<section class="panel" aria-labelledby="docs-title"><div class="panel-head"><div><h2 id="docs-title">Documents</h2>' +
    '<p class="sub" id="revision"></p></div></div><div id="documents"></div>' +
    '<div class="drop" id="drop"><button class="button small" data-action="pick">Choose files</button>' +
    '<p>or drop PDFs, PNGs or JPEGs here · 20 MiB per file</p></div></section>' +
    '<section class="panel chat-panel" aria-labelledby="chat-title"><div class="panel-head"><div><h2 id="chat-title">Ask this workspace</h2>' +
    '<p class="sub">Answers use Ready documents in ' + escape(workspace.name) + '.</p></div></div>' +
    '<div class="chat-log" id="chat-log" aria-live="polite"></div><form class="composer" id="chat-form">' +
    '<label>Document scope<select name="document_id" id="scope"></select></label><div class="composer-line">' +
    '<textarea class="input" name="question" rows="1" aria-label="Question" required minlength="3" maxlength="500" placeholder="Ask a question about these files…"></textarea>' +
    '<button class="button primary" type="submit">Ask ↑</button></div></form></section></div>';
  renderDocuments();
  renderChat(true);
  const drop = $("#drop");
  for (const type of ["dragenter", "dragover"]) drop.addEventListener(type, event => {
    event.preventDefault();
    drop.classList.add("drag");
  });
  drop.addEventListener("dragleave", () => drop.classList.remove("drag"));
  drop.addEventListener("drop", event => {
    event.preventDefault();
    drop.classList.remove("drag");
    upload([...event.dataTransfer.files]).catch(error => notify(error.message));
  });
}

function renderDocuments() {
  if (!$("#documents")) return;
  const docs = state.documents;
  const ready = docs.filter(doc => doc.status === "ready");
  const processing = docs.filter(doc => ["queued", "processing"].includes(doc.status));
  const failed = docs.filter(doc => doc.status === "failed");
  $("#stats").innerHTML = [
    ["✓", ready.length, "Ready to search"], ["◷", processing.length, "In progress"], ["!", failed.length, "Failed jobs"]
  ].map(([symbol, count, label]) => '<div class="stat"><span class="stat-mark" aria-hidden="true">' + symbol +
    '</span><div><small>' + label + '</small><b>' + count + '</b></div></div>').join("");
  $("#revision").textContent = docs.length + (docs.length === 1 ? " file" : " files") + " · Index revision " + state.revision;
  $("#documents").innerHTML = docs.length ? '<ul class="list">' + docs.map(doc => {
    const id = escape(doc.id);
    const name = escape(readable(doc.name));
    const bytes = Math.max(1, Math.round(doc.size / 1024)) + " KB";
    const info = doc.status === "failed" ? title(doc.stage) + " · " + doc.error :
      doc.status === "processing" ? title(doc.stage) + " · Attempt " + doc.attempts : bytes;
    const link = "/?workspace=" + encodeURIComponent(state.workspace) + "&document=" + id + "&page=1";
    return '<li class="doc"><span class="file-icon">' + (doc.media === "application/pdf" ? "PDF" : doc.media === "image/png" ? "PNG" : "JPG") +
      '</span><div><div class="doc-name">' + (doc.status === "ready" ? '<a href="' + link + '" data-action="evidence" data-id="' + id + '">' + name + '</a>' : name) +
      '</div><div class="doc-info' + (doc.status === "failed" ? ' error-text' : '') + '">' + escape(info) +
      '</div></div><div class="doc-actions"><span class="pill ' + doc.status + '">' + title(doc.status) +
      '</span>' + (doc.retryable ? '<button class="button small" data-action="retry" data-id="' + id + '">Retry</button>' : "") +
      '</div></li>';
  }).join("") + '</ul>' : '<p class="empty">Files you upload will appear here.</p>';
  const scope = $("#scope");
  const current = scope.value;
  scope.innerHTML = '<option value="">All Ready documents</option>' +
    options(ready.map(doc => ({ ...doc, name: readable(doc.name) })), current);
}

function examples() {
  const name = activeWorkspace()?.name || "";
  if (name === "Juniper Transit") return [
    "Who supplied our steel stock, timber and safety shoes? What GSTIN is listed for the timber supplier?",
    "Who supplied our steel?", "What is the timber supplier GSTIN?"
  ];
  if (name === "Meridian Venue Works") return [
    "Who supplied our steel, who manufactured it, and what GSTIN belongs to the manufacturer?",
    "Which invoice does credit note CN-RM-071 reference?"
  ];
  if (name === "Cedar Fulfilment") return [
    "What is the claim deadline for a delayed temperature-controlled shipment? Does the service notice state a different deadline, or does the agreement supply it?",
    "What is the CFO's mobile phone number?"
  ];
  return ["Which supplier issued the invoice?", "What amount is shown as the printed total?"];
}

function renderChat(scroll) {
  const log = $("#chat-log");
  if (!log) return;
  if (!state.messages.length && !state.pending) {
    log.innerHTML = '<div class="chat-empty"><h3>Ask a question</h3><p class="sub">Try one of these, or write your own.</p>' +
      examples().map(question => '<button class="suggestion" data-action="suggest" data-question="' +
        escape(question) + '">' + escape(question) + '</button>').join("") + '</div>';
    return;
  }
  log.innerHTML = state.messages.map(message => {
    const citations = message.citations || [];
    const safeAnswer = escape(message.answer).replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/\[(\d+)\]/g, (label, index) => {
        const item = citations[Number(index) - 1];
        return item ? '<a href="' + escape(item.url) + '" data-action="citation">' + label + '</a>' : label;
      });
    return '<article class="exchange"><p class="asked">' + escape(message.question) + '</p>' +
      (message.historical || message.index_revision < state.revision ? '<p class="cache">Earlier index revision · ask again to include newly Ready files</p>' : "") +
      '<div class="answer">' + safeAnswer + '</div><p class="cache">' +
      (message.cache === "hit" ? "Reused query result" : "Fresh search") + " · Index revision " + message.index_revision + '</p>' +
      citations.map((item, index) => '<details class="citation"><summary>[' + (index + 1) + '] ' +
        escape(readable(item.name)) + ' · page ' + item.page + '</summary><p>' + escape(item.section) +
        '</p><blockquote>' + escape(item.text) + '</blockquote>' +
        (item.context && item.context !== item.text ? '<pre>' + escape(item.context) + '</pre>' : "") +
        '<a href="' + escape(item.url) + '" data-action="citation">Open cited page ↗</a></details>').join("") + '</article>';
  }).join("") + (state.pending ? '<p class="cache" role="status">Searching Ready documents…</p>' : "");
  if (scroll) log.scrollTop = log.scrollHeight;
}

async function refreshDocuments(force = false) {
  if (!state.workspace || !state.user || pollBusy && !force) return;
  const id = state.workspace;
  const generation = state.generation;
  if (!force) pollBusy = true;
  try {
    const data = await api(path(id) + "/documents");
    if (state.generation !== generation || state.workspace !== id) return;
    const previousRevision = state.revision;
    const updated = JSON.stringify(state.documents) !== JSON.stringify(data.documents) || state.revision !== data.index_revision;
    state.documents = data.documents;
    state.revision = data.index_revision;
    if (updated || force) renderDocuments();
    if (previousRevision !== state.revision && state.messages.length && !$("#chat-log details[open]")) renderChat(false);
  } finally {
    if (!force) pollBusy = false;
  }
}

async function setWorkspace(id, { update = true } = {}) {
  state.generation++;
  const generation = state.generation;
  const item = state.user.workspaces.find(workspace => workspace.id === id);
  state.workspace = item?.id || null;
  state.firm = item?.firm_id || state.firm;
  state.documents = [];
  state.messages = [];
  state.revision = 0;
  state.pending = false;
  if (dialog.open) dialog.close();
  if (update) history.replaceState(null, "", item ? "/?workspace=" + encodeURIComponent(id) : "/");
  renderShell();
  if (!item) return;
  await Promise.all([
    refreshDocuments(true),
    api(path(id) + "/chat").then(data => {
      if (generation !== state.generation) return;
      state.messages = data.messages;
      renderChat(true);
    })
  ]);
}

async function startSession({ useLink = true, workspace } = {}) {
  const link = new URL(location.href);
  state.user = await api("/api/me");
  const invite = link.searchParams.get("invite");
  const linked = useLink ? link.searchParams.get("workspace") : null;
  const requested = workspace || linked;
  const selected = state.user.workspaces.find(item => item.id === requested);
  state.firm = selected?.firm_id || state.user.firms[0]?.id;
  await setWorkspace(selected?.id || state.user.workspaces.find(item => item.firm_id === state.firm)?.id,
    { update: !invite && !useLink });
  if (invite) {
    dialogOpen("Join an invited practice", '<form class="form" id="join"><input type="hidden" name="name" value="' +
      escape(invite) + '"><p class="sub">Accept using your signed-in email address.</p><button class="button primary">Accept invitation</button></form>');
  }
  if (linked && !selected) {
    dialogOpen("Client workspace unavailable", '<p class="error-box">This session does not have access to the linked workspace.</p>');
  } else if (selected && useLink && link.searchParams.has("document")) {
    await openEvidence(link.searchParams.get("document"), Number(link.searchParams.get("page")) || 1,
      Number(link.searchParams.get("line")) || 0);
  }
}

async function askQuestion(form) {
  if (state.pending || !state.workspace) return;
  const textarea = $("textarea", form);
  const question = textarea.value.trim();
  if (question.length < 3) return;
  const workspace = state.workspace;
  const generation = state.generation;
  const button = $('button[type="submit"]', form);
  const selected = $("#scope").value || null;
  state.pending = true;
  button.disabled = true;
  renderChat(true);
  try {
    const result = await api(path(workspace) + "/chat", { method: "POST", body: { question, document_id: selected } });
    if (state.generation !== generation) return;
    if (textarea.value.trim() === question) textarea.value = "";
    state.messages.push(result);
    state.revision = Math.max(state.revision, result.index_revision);
  } catch (error) {
    notify(error.message);
  } finally {
    if (state.generation === generation) {
      state.pending = false;
      button.disabled = false;
      renderChat(true);
    }
  }
}

async function upload(files) {
  if (!files.length || !state.workspace) return;
  if (files.length > 20) throw new Error("Choose up to 20 files per batch.");
  if (files.reduce((total, file) => total + file.size, 0) > 60 * 1024 * 1024) throw new Error("A batch must be 60 MiB or smaller.");
  const workspace = state.workspace;
  const form = new FormData();
  for (const item of files) form.append("files", item);
  notify("Uploading " + files.length + (files.length === 1 ? " file…" : " files…"));
  try {
    const result = await api(path(workspace) + "/documents", { method: "POST", body: form });
    const errors = result.results.filter(item => item.error);
    const duplicates = result.results.filter(item => item.duplicate).length;
    const queued = result.results.length - errors.length - duplicates;
    notify([queued ? queued + " queued." : "", duplicates ? duplicates + " already in this workspace." : "",
      ...errors.map(item => item.name + " — " + item.error)].filter(Boolean).join(" "));
    if (state.workspace === workspace) await refreshDocuments(true);
  } finally {
    if ($("#files")) $("#files").value = "";
  }
}

const fieldLink = pointer => '<button class="button small" data-action="jump" data-page="' + pointer.page +
  '" data-line="' + (pointer.line || 0) + '">Page ' + pointer.page + (pointer.line ? ' · line ' + pointer.line : "") + '</button>';

async function openEvidence(id, page = 1, line = 0) {
  const workspace = state.workspace;
  const generation = state.generation;
  const base = docPath(id, workspace);
  dialogOpen("Opening evidence", '<p class="sub">Loading the source page…</p>', true);
  try {
    const [output, doc] = await Promise.all([api(base + "/extraction"), api(base)]);
    if (state.generation !== generation || !dialog.open) return;
    state.evidence = { output, doc, base, page, line, tab: "source" };
    renderEvidence();
  } catch (error) {
    if (state.generation === generation && dialog.open) {
      dialogOpen("Evidence unavailable", '<p class="error-box">' + escape(error.message) + '</p>');
    }
  }
}

function renderEvidence() {
  const view = state.evidence;
  if (!view) return;
  const { output, doc, base, tab, line } = view;
  const pageIndex = Math.max(1, Math.min(view.page, output.pages.length));
  const active = output.pages[pageIndex - 1];
  let html = '<div class="actions"><button class="button' + (tab === "source" ? ' primary' : '') +
    '" data-action="evidence-tab" data-id="source">Source &amp; transcription</button><button class="button' +
    (tab === "data" ? ' primary' : '') + '" data-action="evidence-tab" data-id="data">Structured data</button>' +
    '<a class="button" href="' + base + '/original">Download original</a><a class="button" href="' +
    base + '/extraction?download=true">Export JSON</a></div>';
  if (output.warnings.length) {
    html += '<details class="warning-box" style="margin-top:10px"><summary>' + output.warnings.length +
      ' review ' + (output.warnings.length === 1 ? 'item' : 'items') + '</summary><div class="warning-list">' +
      output.warnings.map(warning => '<div>' + escape(warning.message) + ' ' + fieldLink(warning.source) + '</div>').join("") + '</div></details>';
  }
  if (tab === "data") {
    html += structured(output.structured);
  } else {
    const lineItem = active.lines.find(item => item.line === line);
    const box = lineItem?.box;
    const highlight = box ? '<span class="highlight" aria-hidden="true" style="left:' + box[0] * 100 +
      '%;top:' + box[1] * 100 + '%;width:' + (box[2] - box[0]) * 100 + '%;height:' + (box[3] - box[1]) * 100 + '%"></span>' : "";
    html += '<div class="actions" style="margin-top:10px"><label>Page <select id="evidence-page" class="input" style="width:auto">' +
      options(output.pages.map(item => ({ id: item.page, name: item.page + " of " + output.pages.length })), pageIndex) +
      '</select></label><span class="pill">' + (active.method === "ocr" ? "OCR scan" : "Selectable text") + '</span></div>' +
      '<div class="evidence-grid"><div class="page-preview"><img alt="Original evidence, page ' + pageIndex + '" src="' +
      base + "/pages/" + pageIndex + '">' + highlight + '</div><div class="transcription" aria-label="Page transcription">' +
      active.lines.map(item => '<button class="line' + (line === item.line ? " active" : "") + '" data-action="jump" data-page="' +
        pageIndex + '" data-line="' + item.line + '"><span>' + item.line + '</span><span>' + escape(item.text) +
        '</span></button>').join("") + '</div></div>';
  }
  dialogOpen(readable(doc.name), html, true);
  $(".line.active", dialog)?.scrollIntoView({ block: "nearest" });
}

function structured(data) {
  let html = '<p class="sub">Document type · ' + escape(title(data.type)) + '</p>';
  const row = cells => '<tr>' + cells.map(cell => '<td>' + cell + '</td>').join("") + '</tr>';
  const table = (head, body) => '<div class="table-wrap"><table><thead><tr>' + head.map(heading =>
    '<th scope="col">' + escape(heading) + '</th>').join("") + '</tr></thead><tbody>' + body + '</tbody></table></div>';
  const fields = Object.entries(data.fields);
  if (fields.length) html += table(["Field", "Value", "Source"], fields.map(([key, field]) =>
    row([escape(title(key)), escape(field.value), fieldLink(field.source)])).join(""));
  if (data.reconciliation) {
    const r = data.reconciliation;
    html += '<p class="sub">' + escape(title(r.basis)) + ' ' + escape(r.subtotal_used) + ' · Adjustments ' + escape(r.adjustments) +
      ' · Printed ' + escape(r.displayed) + ' · Difference ' + escape(r.difference) + ' ' + fieldLink(r.source) + '</p>';
  }
  if (data.line_items.length) {
    html += '<h3>Line items (' + data.line_items.length + ')</h3>' + table(["Description", "Quantity", "Unit price", "Amount", "Source"],
      data.line_items.map(item => row([escape(item.description), escape(item.quantity ?? "—"),
        escape(item.unit_price ?? "—"), escape(item.amount ?? "—"), fieldLink(item.source)])).join(""));
  }
  if (data.tax_lines.length) {
    const columns = Object.keys(data.tax_lines[0].cells);
    html += '<h3>Tax lines (' + data.tax_lines.length + ')</h3>' + table([...columns, "Source"],
      data.tax_lines.map(item => row([...columns.map(key => escape(item.cells[key] ?? "—")), fieldLink(item.source)])).join(""));
  }
  if (data.annotations.length) {
    html += '<h3>Scan annotations for review</h3>' + table(["Transcription", "Source"],
      data.annotations.map(item => row([escape(item.text), fieldLink(item.source)])).join(""));
  }
  if (!fields.length && !data.line_items.length && !data.tax_lines.length && !data.annotations.length) {
    html += '<p class="empty">Review extracted content in the page transcription.</p>';
  }
  return html;
}

async function showTeam() {
  const firm = activeFirm();
  const people = await api("/api/firms/" + firm.id + "/members");
  const clients = state.user.workspaces.filter(item => item.firm_id === firm.id);
  dialogOpen("Team & access", '<form class="form" id="invite"><h3>Invite a member</h3>' +
    '<label>Email<input name="email" type="email" required></label><label>Role<select name="role">' +
    '<option value="accountant">Accountant</option><option value="client">Client</option><option value="admin">Administrator</option>' +
    '</select></label><label>Client workspace<select name="workspace"><option value="">Select a client</option>' +
    options(clients, state.workspace) + '</select></label><button class="button primary">Create invite link</button></form>' +
    '<div id="invite-result"></div><div class="members"><h3>Firm members</h3>' + people.map(person =>
      '<div class="person"><strong>' + escape(person.name) + '</strong><span class="sub">' + escape(person.email) +
      ' · ' + title(person.role) + '</span>' +
      person.workspaces.map(workspace => '<div class="actions"><span>' + escape(workspace.name) +
        '</span><button class="button small" data-action="unassign" data-id="' + escape(person.id) +
        '" data-workspace="' + escape(workspace.id) + '">Remove access</button></div>').join("") +
      (["client", "accountant"].includes(person.role) && clients.length ?
        '<form class="form assignment" data-id="' + escape(person.id) + '"><select name="workspace" aria-label="Client workspace">' +
        options(clients) + '</select><button class="button small">Assign</button></form>' : "") + '</div>').join("") + '</div>');
}

const actions = {
  close: () => dialog.close(),
  "auth-mode": button => { state.auth = button.dataset.id; landing(); },
  demo: async button => {
    await api("/api/demo/" + encodeURIComponent(button.dataset.id), { method: "POST" });
    await startSession({ useLink: Boolean(new URL(location.href).searchParams.get("workspace")) });
  },
  logout: async () => {
    await api("/api/auth/logout", { method: "POST" });
    state.user = null;
    state.generation++;
    history.replaceState(null, "", "/");
    landing();
  },
  workspace: button => setWorkspace(button.dataset.id),
  pick: () => $("#files")?.click(),
  retry: async button => {
    await api(docPath(button.dataset.id) + "/retry", { method: "POST" });
    notify("Retry queued.");
    await refreshDocuments(true);
  },
  "new-firm": () => dialogOpen("Create a practice", '<form class="form" id="new-firm"><label>Practice name<input name="name" maxlength="100" required></label><button class="button primary">Create practice</button></form>'),
  "new-client": () => dialogOpen("Create a client workspace", '<form class="form" id="new-client"><label>Client name<input name="name" maxlength="100" required></label><button class="button primary">Create workspace</button></form>'),
  team: showTeam,
  unassign: async button => {
    await api("/api/firms/" + state.firm + "/members/" + button.dataset.id + "/assignments", {
      method: "DELETE", body: { workspace: button.dataset.workspace }
    });
    await showTeam();
  },
  samples: () => dialogOpen("Upload sample files", '<p class="sub">Use these fictional files to try OCR, duplicate detection and recovery.</p>' +
    '<div class="actions" style="margin-top:12px">' + [
      ["text", "Text invoice"], ["scan", "Scanned invoice"], ["rotated", "Rotated scan"],
      ["bad", "Damaged PDF"], ["recovery", "Simulated indexing failure"]
    ].map(([id, label]) => '<button class="button" data-action="sample" data-id="' + id + '">' + label + '</button>').join("") + '</div>'),
  sample: async button => {
    const result = await api(path() + "/samples/" + button.dataset.id, { method: "POST" });
    notify(result.duplicate ? "These bytes are already in this workspace." : "Sample queued.");
    await refreshDocuments(true);
  },
  suggest: button => {
    const field = $('#chat-form textarea');
    field.value = button.dataset.question;
    field.focus();
  },
  evidence: button => openEvidence(button.dataset.id),
  citation: async anchor => {
    const url = new URL(anchor.href);
    await openEvidence(url.searchParams.get("document"), Number(url.searchParams.get("page")), Number(url.searchParams.get("line")));
  },
  "evidence-tab": button => {
    state.evidence.tab = button.dataset.id;
    renderEvidence();
  },
  jump: button => {
    state.evidence.tab = "source";
    state.evidence.page = Number(button.dataset.page);
    state.evidence.line = Number(button.dataset.line);
    renderEvidence();
  },
  copy: async () => {
    const field = $("#invite-link");
    try {
      await navigator.clipboard.writeText(field.value);
      notify("Invite link copied.");
    } catch {
      field.focus();
      field.select();
    }
  }
};

document.addEventListener("click", async event => {
  const target = event.target.closest("[data-action]");
  if (!target || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  const action = actions[target.dataset.action];
  if (!action) return;
  event.preventDefault();
  try {
    await action(target);
  } catch (error) {
    notify(error.message);
  }
});

document.addEventListener("change", async event => {
  const target = event.target;
  try {
    if (target.id === "firm") {
      state.firm = target.value;
      await setWorkspace(state.user.workspaces.find(item => item.firm_id === state.firm)?.id);
    } else if (target.id === "profile") {
      await api("/api/demo/" + encodeURIComponent(target.value), { method: "POST" });
      await startSession({ useLink: false });
    } else if (target.id === "files") {
      await upload([...target.files]);
    } else if (target.id === "evidence-page") {
      state.evidence.page = Number(target.value);
      state.evidence.line = 0;
      renderEvidence();
    }
  } catch (error) {
    notify(error.message);
  }
});

document.addEventListener("submit", async event => {
  const form = event.target;
  event.preventDefault();
  if (form.id === "chat-form") { await askQuestion(form); return; }
  const body = Object.fromEntries(new FormData(form));
  const submit = $("button", form);
  if (submit) submit.disabled = true;
  $(".error-box", form)?.remove();
  try {
    if (form.id === "auth") {
      const url = new URL(location.href);
      body.invite = url.searchParams.get("invite");
      await api("/api/auth/" + state.auth, { method: "POST", body });
      url.searchParams.delete("invite");
      history.replaceState(null, "", url);
      await startSession();
    } else if (form.id === "join") {
      await api("/api/invitations/accept", { method: "POST", body });
      history.replaceState(null, "", "/");
      await startSession({ useLink: false });
    } else if (form.id === "new-firm") {
      const result = await api("/api/firms", { method: "POST", body });
      state.user = await api("/api/me");
      state.firm = result.id;
      await setWorkspace(null);
      notify("Practice created.");
    } else if (form.id === "new-client") {
      const result = await api("/api/firms/" + state.firm + "/workspaces", { method: "POST", body });
      await startSession({ useLink: false, workspace: result.id });
      notify("Client workspace created.");
    } else if (form.id === "invite") {
      body.workspace ||= null;
      const result = await api("/api/firms/" + state.firm + "/invitations", { method: "POST", body });
      $("#invite-result").innerHTML = '<div class="form" style="margin-top:10px"><label>Single-use invitation link · expires in 24 hours' +
        '<input id="invite-link" readonly value="' + escape(location.origin + result.invite_url) +
        '"></label><button class="button small" data-action="copy">Copy link</button></div>';
    } else if (form.classList.contains("assignment")) {
      await api("/api/firms/" + state.firm + "/members/" + form.dataset.id + "/assignments", { method: "PUT", body });
      await showTeam();
    }
  } catch (error) {
    formError(form, error.message);
  } finally {
    if (submit) submit.disabled = false;
  }
});

setInterval(() => {
  if (!document.hidden) refreshDocuments().catch(error => {
    if (error.status === 401) {
      state.user = null;
      state.generation++;
      if (dialog.open) dialog.close();
      landing();
    }
  });
}, 1800);

(async () => {
  try {
    state.demo = (await api("/api/config")).demo;
    await startSession();
  } catch (error) {
    if (error.status !== 401) notify(error.message);
    landing();
  }
})();
