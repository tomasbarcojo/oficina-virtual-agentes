"use strict";

const $ = id => document.getElementById(id);
const dialog = $("detail");
const tmuxGuide = $("tmux-guide");
const markdown = window.markdownit?.({html: false, breaks: true});
if (markdown) {
  markdown.validateLink = url => /^https?:\/\//i.test(url);
  markdown.renderer.rules.image = (tokens, index) => markdown.utils.escapeHtml(tokens[index].content);
}
const displayedMarkdown = new WeakMap();
const labels = {
  working: "Trabajando", waiting: "Te necesita", idle: "En pausa",
  failed: "Con error", done: "Terminó", closed: "Cerrada", stale: "Colgada",
};
let engineName = "Claude";
const roles = {
  lead: "Orquestador de la oficina", "team-lead": "Líder de equipo", session: "Sesión independiente",
  member: "Integrante del equipo", helper: "Subagente",
};
let agents = [];
let filter = "all";
let selection = "";
let loading = false;
let lastSignature = "";
let requestToken = "";
let officeLeader = "";
let replyKey = "";
let readOnly = false;
let permissionKey = "";
let historySignature = "";
let historyCursor;
let historyMessages = new Map();
let historyLoad = null;
let delegationSignature = "";
// Messages sent from this page that Claude has not answered yet, by session id.
const sentMessages = new Map();
const replyDrafts = new Map();
const attachmentDrafts = new Map();
const attachmentTypes = ".pdf,.doc,.docx,.odt,.rtf,.ppt,.pptx,.xls,.xlsx,.ods,.csv,.tsv,.txt,.md,.json,.png,.jpeg,.jpg,.gif,.webp,.heic,.bmp,.mp4,.mov,.webm,.m4v,.mkv";

function element(tag, name, text) {
  const node = document.createElement(tag);
  if (name) node.className = name;
  if (text) node.textContent = text;
  return node;
}

function modelLabel(model) {
  if (!model) return "";
  const alias = model.replace(/^claude-/, "").replace(/-\d{8}$/, "");
  const match = /^(opus|sonnet|haiku|fable)(?:-(\d+(?:-\d+)*))?$/i.exec(alias);
  if (!match) return model;
  const family = match[1][0].toUpperCase() + match[1].slice(1).toLowerCase();
  return match[2] ? family + " " + match[2].replaceAll("-", ".") : family;
}

function renderMarkdown(id, text = "") {
  const container = $(id);
  if (displayedMarkdown.get(container) === text) return;
  if (markdown) {
    container.innerHTML = markdown.render(text);
  } else {
    container.textContent = text;
  }
  displayedMarkdown.set(container, text);
}

function updateWorkClocks() {
  const now = Date.now() / 1000;
  for (const clock of document.querySelectorAll("[data-working-since]")) {
    const elapsed = Math.max(0, Math.floor(now - Number(clock.dataset.workingSince)));
    const hours = Math.floor(elapsed / 3600);
    const minutes = Math.floor(elapsed / 60) % 60;
    const seconds = elapsed % 60;
    clock.textContent = hours ? `${hours} h ${minutes} min`
      : minutes ? `${minutes} min ${String(seconds).padStart(2, "0")} s` : `${seconds} s`;
  }
}

/** What to show while a session is processing, from the state the server reads (null when it is free). */
function busyState(agent) {
  const sent = sentMessages.get(agent.id);
  if (sent?.sending) return {label: "Enviando tu mensaje…", since: sent.at};
  const working = agent.status === "working";
  const queued = agent.queued?.length || 0;
  if (sent) {
    sent.worked ||= working;
    const answered = (agent.latestReply || "") !== sent.reply;
    // Done once the session needs the owner, died, or is free again after working or replying.
    if (["waiting", "stale", "closed", "failed"].includes(agent.status) || (!working && !queued && (sent.worked || answered))) {
      sentMessages.delete(agent.id);
    }
  }
  if (["waiting", "stale", "closed", "failed"].includes(agent.status)) return null;
  if (working) return {label: queued ? "Trabajando… · tu mensaje está en cola" : "Trabajando…", since: agent.workingSince};
  if (queued) return {label: "Tu mensaje está en cola…", since: sentMessages.get(agent.id)?.at};
  return sentMessages.has(agent.id) ? {label: "Claude lo recibió, esperando respuesta…", since: sent.at} : null;
}

function executionEntries(agent, includeFinished = false) {
  const execution = agent.execution || {};
  const jobs = execution.jobs || [];
  const active = jobs.filter(job => job.state === "running").map(job => ({...job, kind: "En segundo plano"}));
  const foreground = agent.status === "working" ? (execution.foreground || []).map(tool => ({...tool, kind: "En ejecución", state: "running"})) : [];
  const lastActivity = agent.status === "working" && !foreground.length && agent.activity ? [{kind: "Última actividad", label: agent.activity}] : [];
  const report = execution.reportedWait ? [{kind: "Claude informó", label: execution.reportedWait, state: "reported"}] : [];
  const team = (agent.teamTasks || []).map(task => task.dependencies.length
    ? {kind: "Espera del equipo", label: `${task.label} · Depende de ${task.dependencies.join(", ")}`, state: "dependency"}
    : {kind: "Tarea del equipo", label: task.label});
  const done = includeFinished ? jobs.filter(job => job.state !== "running").sort((a, b) => b.endedAt - a.endedAt).slice(0, 4)
    .map(job => ({...job, kind: {done: "Terminó", failed: "Falló", stopped: "Se detuvo"}[job.state]})) : [];
  // A sent message the server does not report as "working" yet still shows in the live list.
  const sent = agent.busy && agent.status !== "working"
    ? [{kind: "Mensaje enviado", label: agent.busy.label, state: "running", startedAt: agent.busy.since}] : [];
  return [...sent, ...active, ...foreground, ...team, ...report, ...lastActivity, ...done];
}

function activityRow(entry, agent) {
  const row = element("li", "execution-row");
  row.dataset.state = entry.state || "last";
  const body = element(agent ? "button" : "div", "execution-item");
  if (agent) {
    body.type = "button";
    body.addEventListener("click", () => openAgent(agent.id));
  }
  const meta = element("span", "execution-meta");
  meta.append(element("span", "execution-kind", entry.kind));
  if (entry.state === "running" && entry.startedAt) {
    const clock = element("span", "work-clock");
    clock.dataset.workingSince = entry.startedAt;
    meta.append(clock);
  } else if (entry.endedAt) {
    const when = new Date(entry.endedAt * 1000).toLocaleTimeString("es-AR", {hour: "2-digit", minute: "2-digit"});
    meta.append(element("span", "execution-time", when));
  }
  body.append(meta);
  if (agent) body.append(element("strong", "", agent.name));
  body.append(element("span", "execution-label", entry.label));
  row.append(body);
  return row;
}

function renderActivity() {
  const recentCutoff = Date.now() / 1000 - 15 * 60;
  const entries = agents.flatMap(agent => executionEntries(agent, true)
    .filter(entry => !entry.endedAt || entry.endedAt >= recentCutoff).map(entry => ({entry, agent})));
  const priorities = {"Mensaje enviado": 0, "En segundo plano": 0, "En ejecución": 1, "Espera del equipo": 2, "Tarea del equipo": 3,
    "Terminó": 4, "Falló": 4, "Se detuvo": 4, "Claude informó": 5, "Última actividad": 6};
  entries.sort((a, b) => priorities[a.entry.kind] - priorities[b.entry.kind]);
  $("live-activity").hidden = !entries.length;
  $("live-count").textContent = entries.length;
  $("live-items").replaceChildren(...entries.map(({entry, agent}) => activityRow(entry, agent)));
}

function renderSessionActivity(agent) {
  const entries = executionEntries(agent, true);
  $("detail-progress").hidden = !entries.length;
  $("detail-progress-label").textContent = entries.length
    ? `${entries[0].kind} · ${entries[0].label}` : "Actividad de la sesión";
  $("detail-progress-items").replaceChildren(...entries.map(entry => activityRow(entry)));
}

function renderDelegations(entries = []) {
  const details = $("detail-delegations");
  details.hidden = !entries.length;
  const signature = JSON.stringify(entries);
  if (signature === delegationSignature) return;
  delegationSignature = signature;
  $("detail-delegations-label").textContent = `Delegaciones · ${entries.length}`;
  const rows = entries.map(entry => {
    const row = element("li", "delegation");
    const runtime = entry.observed;
    const status = entry.status === "fallida" ? "Falló el envío"
      : entry.status === "autorizada" ? "Esperando confirmación" : "Sin uso observado";
    row.append(
      element("strong", "", entry.task),
      element("span", "delegation-target", entry.target),
      element("p", "delegation-reason", entry.reason),
      element("p", "", `Elegido · ${modelLabel(entry.model)} · ${entry.effort}`),
      element("p", "", runtime
        ? `Usado · ${modelLabel(runtime.model)} · ${runtime.effort || "Effort sin registrar"}` : status),
    );
    return row;
  });
  $("delegation-list").replaceChildren(...rows);
}

function since(seconds) {
  const hours = Math.floor(seconds / 3600);
  return hours ? `${hours} h ${Math.floor(seconds / 60) % 60} min` : `${Math.floor(seconds / 60)} min`;
}

function render() {
  const previouslyFocused = document.activeElement?.dataset.agent;
  const waiting = agents.filter(agent => agent.status === "waiting");
  $("working-count").textContent = agents.filter(agent => agent.status === "working").length;
  $("waiting-count").textContent = waiting.length;
  $("idle-count").textContent = agents.filter(agent => agent.status === "idle").length;
  $("badge").textContent = waiting.length;
  const visible = agents.filter(agent => filter === "all" ? agent.status !== "closed" : agent.status === filter);
  for (const agent of agents) agent.busy = busyState(agent);
  officeMap.sync(agents, visible, officeLeader);
  renderActivity();
  $("map-empty").hidden = visible.length > 0;
  updateWorkClocks();
  const requests = waiting.map(agent => {
    const button = element("button", "request");
    button.type = "button";
    button.dataset.agent = agent.id;
    button.append(element("span", "request-kind", agent.question?.[0] || "En espera"),
      element("strong", "", agent.name),
      element("p", "", (agent.question?.[1] || "Hay una consulta en la sesión.").replace(/[*#]+/g, "")),
      element("span", "open", "Abrir consulta ↗"));
    button.addEventListener("click", () => openAgent(agent.id));
    return button;
  });
  $("inbox").closest(".inbox").hidden = requests.length === 0;
  $("inbox").replaceChildren(...requests);
  if (previouslyFocused && !dialog.open) {
    const item = [...document.querySelectorAll("[data-agent]:not([hidden])")]
      .find(el => el.dataset.agent === previouslyFocused);
    if (item && item !== document.activeElement) item.focus({preventScroll: true});
  }
  if (dialog.open) updateDialog();
}

function renderChat(agent, prepend = false) {
  const scroll = $("chat-scroll");
  const previousTop = scroll.scrollTop;
  const previousHeight = scroll.scrollHeight;
  if (Array.isArray(agent.chat)) {
    for (const message of agent.chat) if (Number.isInteger(message.id)) historyMessages.set(message.id, message);
    if (historyCursor === undefined || prepend) historyCursor = agent.chatBefore ?? null;
  }
  const hasPrevious = Number.isInteger(historyCursor);
  $("chat-older").hidden = !hasPrevious;
  const history = historyMessages.size ? [...historyMessages.values()].sort((a,b) => a.id - b.id)
    : agent.chat ?? (agent.latestReply ? [{role: "assistant", text: agent.latestReply}] : []);
  const queued = agent.queued || [];
  const signature = JSON.stringify([history, queued]);
  if (signature === historySignature) return;
  const atBottom = !historySignature || previousHeight - scroll.clientHeight - previousTop < 48;
  const items = history.map(message => {
    if (message.role === "user" && /^\[Request interrupted by user[^\]]*\]$/.test(message.text || "")) {
      return element("li", "chat-note", "Se interrumpió el paso que Claude estaba haciendo.");
    }
    const row = element("li", "chat-message");
    row.dataset.role = message.role;
    const human = message.role === "user";
    const author = element("strong", "chat-author", human ? "Vos" : engineName);
    if (message.midTurn) author.append(element("span", "tag info", "llegó mientras trabajaba"));
    row.append(author);
    if (message.text) {
      const body = element("div", human ? "chat-user-text" : "session-markdown");
      if (human || !markdown) body.textContent = message.text;
      else body.innerHTML = markdown.render(message.text);
      row.append(body);
    }
    if (message.attachments?.length) {
      const group = element("div", "chat-attachments");
      const label = message.attachments.length === 1 ? "Archivo adjunto" : "Archivos adjuntos";
      const files = element("ul", "attachment-list");
      files.setAttribute("aria-label", "Archivos adjuntos");
      for (const name of message.attachments) files.append(element("li", "attachment-chip", name));
      group.append(element("span", "chat-attachments-label", label), files);
      row.append(group);
    }
    return row;
  });
  for (const text of queued) {
    const row = element("li", "chat-message");
    row.dataset.role = "user";
    row.dataset.state = "queued";
    const author = element("strong", "chat-author", "Vos");
    author.append(element("span", "tag", "En cola · Claude lo lee al terminar el paso actual"));
    row.append(author, element("div", "chat-user-text", text));
    items.push(row);
  }
  $("chat-history").replaceChildren(...items);
  $("chat-empty").hidden = history.length + queued.length > 0;
  scroll.scrollTop = prepend ? previousTop + scroll.scrollHeight - previousHeight
    : atBottom ? scroll.scrollHeight : previousTop;
  historySignature = signature;
}

$("load-older-chat").addEventListener("click", async () => {
  if (!Number.isInteger(historyCursor) || historyLoad) return;
  const target = selection;
  const active = new AbortController();
  historyLoad = active;
  const button = $("load-older-chat");
  const status = $("chat-older-status");
  button.disabled = true;
  status.textContent = "";
  try {
    const response = await fetch(`/api/office?chat=${encodeURIComponent(target)}&before=${historyCursor}`, {
      cache: "no-store", signal: AbortSignal.any([active.signal, AbortSignal.timeout(10000)]),
    });
    if (!response.ok) throw new Error("history unavailable");
    const data = await response.json();
    const older = data.agents.find(agent => agent.id === target);
    if (!older || !Array.isArray(older.chat)) throw new Error("history missing");
    if (historyLoad === active && selection === target && dialog.open) renderChat(older, true);
  } catch {
    if (historyLoad === active && !active.signal.aborted) status.textContent = "No se pudieron cargar los mensajes anteriores.";
  } finally {
    if (historyLoad === active) {
      historyLoad = null;
      button.disabled = false;
    }
  }
});

function renderBusy(busy) {
  const row = $("chat-busy");
  const appeared = Boolean(busy) && row.hidden;
  row.hidden = !busy;
  if ($("chat-busy-label").textContent !== (busy?.label || "")) $("chat-busy-label").textContent = busy?.label || "";
  const clock = $("chat-busy-clock");
  clock.hidden = !(busy?.since > 0);
  if (clock.hidden) delete clock.dataset.workingSince;
  else clock.dataset.workingSince = busy.since;
  return appeared;
}

function updateDialog() {
  const agent = agents.find(item => item.id === selection);
  if (!agent) {
    $("detail-activity").textContent = "Esta sesión ya no figura activa.";
    $("detail-runtime").hidden = true;
    renderDelegations();
    $("detail-clock").hidden = true;
    delete $("detail-clock").dataset.workingSince;
    $("copy").hidden = true;
    $("reply-form").hidden = true;
    $("reply-help").hidden = true;
    $("permission-section").hidden = true;
    $("detail-question").hidden = true;
    $("session-controls").hidden = true;
    $("detail-progress").hidden = true;
    $("chat-busy").hidden = true;
    return;
  }
  const parent = agents.find(item => item.id === agent.parent);
  $("detail-role").textContent = [roles[agent.role], labels[agent.status]].join(" · ");
  const runtime = agent.runtime;
  $("detail-runtime").hidden = false;
  $("detail-model").textContent = modelLabel(runtime?.model) || "Sin registrar";
  $("detail-model").title = runtime?.model || "";
  $("detail-effort").textContent = runtime?.effort || "Sin registrar";
  $("detail-runtime").title = "Modelo · Effort" + (runtime?.source === "observed" ? " (último uso)"
    : runtime?.source === "configured" ? " (configuración)" : "");
  renderDelegations(agent.delegations);
  const clock = $("detail-clock");
  clock.hidden = agent.status !== "working" || !(agent.workingSince > 0);
  if (clock.hidden) delete clock.dataset.workingSince;
  else clock.dataset.workingSince = agent.workingSince;
  updateWorkClocks();
  $("detail-name").textContent = agent.name;
  $("detail-activity").textContent = agent.activity || "Sin actividad registrada.";
  $("recent-activity").hidden = !agent.recent?.length;
  $("activity-list").replaceChildren(...(agent.recent || []).map(text => element("li", "", text)));
  const warning = $("detail-warning");
  warning.hidden = !(agent.status === "stale" || agent.silentFor);
  warning.className = agent.status === "stale" ? "detail-warning" : "detail-warning warn";
  warning.textContent = agent.status === "stale"
    ? "Esta sesión figura como activa, pero su panel de tmux ya no existe: no está trabajando. Podés quitarla de la oficina."
    : agent.silentFor ? `Figura trabajando, pero no escribe nada hace ${since(agent.silentFor)}. Puede estar trabada: mirala en tmux o mandale un mensaje.` : "";
  $("session-controls").hidden = !agent.canClose && !agent.canForceClose && agent.status !== "closed" && !agent.canDismiss;
  document.querySelector('[data-session-action="dismiss"]').hidden = !agent.canDismiss;
  document.querySelector('[data-session-action="close"]').hidden = !agent.canClose;
  document.querySelector('[data-session-action="force"]').hidden = !agent.canForceClose;
  document.querySelector('[data-session-action="delete"]').hidden = agent.status !== "closed";
  $("detail-question").hidden = !agent.question;
  if (agent.question) {
    $("question-label").textContent = agent.question[0];
    renderMarkdown("question-body", agent.question[1]);
  }
  const reply = Boolean(agent.replyKey && replyKey === agent.replyKey);
  const canWrite = agent.canSend;
  $("question-note").hidden = !(agent.question && agent.canSend && !reply);
  $("reply-form").hidden = !reply && !canWrite;
  $("reply-help").hidden = !reply && !canWrite;
  $("permission-section").hidden = !agent.canApprove;
  $("reply-label").textContent = reply ? "Tu respuesta" : "Mensaje para esta sesión";
  $("reply-message").placeholder = reply ? "Escribí tu respuesta…" : "Escribí un mensaje…";
  $("send-reply").setAttribute("aria-label", reply ? "Responder al agente" : "Enviar mensaje a la sesión");
  $("detail-location").textContent = ["closed", "stale"].includes(agent.status) ? "" : agent.replyKey && replyKey !== agent.replyKey ?
    "La consulta cambió. Cerrala y abrila de nuevo para responder." :
    agent.canSend ? `Conversación original conectada · ${agent.channel}` : readOnly ? "Vista previa: desde esta copia no se envía nada." : parent ?
    `En Claude Code, abrí ${parent.name} y seleccioná ${agent.alias || agent.name} en el panel de agentes.` :
    agent.command ? "Abrí esta sesión en una terminal para responder." :
      `Respondé en la terminal donde está abierta ${agent.alias || agent.name}.`;
  $("copy").hidden = !agent.command;
  renderSessionActivity(agent);
  const scroll = $("chat-scroll");
  const follow = scroll.scrollHeight - scroll.clientHeight - scroll.scrollTop < 48;
  const appeared = renderBusy(agent.busy);
  updateWorkClocks();
  renderChat(agent);
  if (appeared && follow) scroll.scrollTop = scroll.scrollHeight;
}

function openAgent(id) {
  selection = id;
  replyKey = agents.find(item => item.id === id)?.replyKey || "";
  permissionKey = "";
  $("permission-box").hidden = true;
  $("permission-feedback").textContent = "";
  $("copy-feedback").textContent = "";
  $("reply-feedback").textContent = "";
  $("reply-suggestion").hidden = true;
  $("reply-message").value = replyDrafts.get(id) || "";
  renderAttachments("reply", id);
  historySignature = "";
  historyCursor = undefined;
  historyMessages = new Map();
  historyLoad?.abort();
  historyLoad = null;
  $("load-older-chat").disabled = false;
  $("chat-older-status").textContent = "";
  $("session-controls").open = false;
  $("detail-progress").open = false;
  $("detail-delegations").open = false;
  $("session-feedback").textContent = "";
  updateDialog();
  if (!dialog.open) {
    dialog.showModal();
    $("chat-scroll").scrollTop = $("chat-scroll").scrollHeight;
  }
  refresh();
}

async function refresh() {
  if (loading) return;
  loading = true;
  $("refresh").disabled = true;
  try {
    const path = dialog.open ? `/api/office?chat=${encodeURIComponent(selection)}` : "/api/office";
    const response = await fetch(path, {cache: "no-store", signal: AbortSignal.timeout(6500)});
    if (!response.ok) throw new Error("office unavailable");
    const data = await response.json();
    requestToken = data.requestToken;
    engineName = data.engine === "codex" ? "Codex" : "Claude";
    readOnly = Boolean(data.readOnly);
    const previousLeader = officeLeader;
    officeLeader = data.primaryLeader || "";
    if (officeLeader !== previousLeader) renderAttachments("task", officeLeader);
    const signature = JSON.stringify(data.agents);
    agents = data.agents;
    if (signature !== lastSignature) render();
    lastSignature = signature;
    $("start-leader").hidden = Boolean(officeLeader) || !data.canStartOffice || data.officeStarted;
    $("task-form").hidden = !officeLeader;
    const leader = agents.find(agent => agent.id === officeLeader);
    $("copy-pm").hidden = !leader?.command;
    if (officeLeader !== previousLeader) $("copy-pm-feedback").textContent = "";
    $("dispatch-description").textContent = leader ? leader.name :
      data.officeStarted ? `Esperando que ${engineName} termine de iniciar…` : data.canStartOffice ?
        "Abrí un orquestador para enviar tareas desde esta página." : `La oficina necesita ${engineName} para enviar tareas.`;
    $("connection").textContent = "En vivo";
    $("connection").dataset.live = "true";
    $("connection").title = `Última lectura: ${new Date(data.updated * 1000).toLocaleTimeString("es-AR")}`;
  } catch {
    $("connection").textContent = "Sin conexión";
    $("connection").dataset.live = "false";
    $("connection").title = "Verificá que el servidor de la oficina esté corriendo.";
  } finally {
    $("refresh").disabled = false;
    loading = false;
    updateTodoNotice();
  }
}

async function post(path, payload) {
  const response = await fetch(path, {
    method: "POST", headers: {"Content-Type": "application/json", "X-Office-Token": requestToken},
    body: JSON.stringify(payload), signal: AbortSignal.timeout(20000),
  });
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(data.error || "Claude Code no recibió este envío.");
    error.suggestionKey = data.suggestionKey;
    throw error;
  }
  return data;
}

function attachmentKey(scope, target) {
  return `${scope}:${target}`;
}

function renderAttachments(scope, target) {
  const list = $(`${scope}-attachments`);
  const key = attachmentKey(scope, target);
  const drafts = attachmentDrafts.get(key) || [];
  list.hidden = !drafts.length;
  list.replaceChildren(...drafts.map(draft => {
    const chip = element("li", "attachment-chip");
    const name = element("span", "", draft.file.name);
    name.title = draft.file.name;
    const remove = element("button", "attachment-remove", "×");
    remove.type = "button";
    remove.setAttribute("aria-label", `Quitar ${draft.file.name}`);
    remove.addEventListener("click", () => {
      attachmentDrafts.set(key, drafts.filter(item => item !== draft));
      $(`${scope}-suggestion`).hidden = true;
      renderAttachments(scope, target);
    });
    chip.append(name, remove);
    return chip;
  }));
}

function bindAttachments(scope, targetForScope) {
  const form = $(`${scope}-form`);
  const picker = $(`${scope}-files`);
  const feedback = $(`${scope}-feedback`);
  const allowed = new Set(attachmentTypes.split(","));
  picker.accept = attachmentTypes;
  const stage = files => {
    const target = targetForScope();
    if (!target || !files.length) return;
    const key = attachmentKey(scope, target);
    const items = [...(attachmentDrafts.get(key) || [])];
    let rejected = 0;
    for (const file of files) {
      const extension = file.name.slice(file.name.lastIndexOf(".")).toLowerCase();
      if (items.length === 8 || !allowed.has(extension) || !file.size || file.size > 100 * 1024 * 1024) rejected++;
      else items.push({file});
    }
    attachmentDrafts.set(key, items);
    $(`${scope}-suggestion`).hidden = true;
    feedback.dataset.error = String(rejected > 0);
    feedback.textContent = rejected ? "Algunos archivos no se agregaron. Podés enviar hasta 8 archivos compatibles de hasta 100 MB cada uno." : "";
    renderAttachments(scope, target);
  };
  $(`${scope}-attach`).addEventListener("click", () => picker.click());
  picker.addEventListener("change", () => { stage(picker.files); picker.value = ""; });
  $(`${scope}-message`).addEventListener("paste", event => {
    if (!event.clipboardData?.files.length) return;
    stage(event.clipboardData.files);
  });
  form.addEventListener("dragover", event => {
    if (!event.dataTransfer.types.includes("Files")) return;
    event.preventDefault();
    form.dataset.draggingFiles = "true";
  });
  form.addEventListener("dragleave", event => {
    if (!form.contains(event.relatedTarget)) delete form.dataset.draggingFiles;
  });
  form.addEventListener("drop", event => {
    if (!event.dataTransfer.files.length) return;
    event.preventDefault();
    delete form.dataset.draggingFiles;
    stage(event.dataTransfer.files);
  });
}

async function uploadAttachment(draft, target) {
  if (draft.id) return draft.id;
  const response = await fetch("/api/attachment", {
    method: "POST", signal: AbortSignal.timeout(180000), body: draft.file,
    headers: {"Content-Type": "application/octet-stream", "X-Office-Token": requestToken,
      "X-Office-Target": encodeURIComponent(target), "X-Office-File-Name": encodeURIComponent(draft.file.name)},
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "No pude guardar el adjunto.");
  draft.id = data.id;
  return draft.id;
}

async function sendOfficeMessage(payload, submitter, suggestionButton, isCurrent) {
  const scope = payload.kind === "task" ? "task" : "reply";
  const key = attachmentKey(scope, payload.target);
  const drafts = attachmentDrafts.get(key);
  const primary = suggestionButton.form.querySelector(".primary[type=submit]");
  const confirmed = submitter === suggestionButton;
  if (confirmed) {
    payload.suggestionKey = suggestionButton.value;
    primary.disabled = true;
  }
  suggestionButton.hidden = true;
  const sent = {at: Date.now() / 1000, sending: true, worked: false,
    reply: agents.find(item => item.id === payload.target)?.latestReply || ""};
  sentMessages.set(payload.target, sent);
  render();
  try {
    if (drafts?.length) {
      $(`${scope}-feedback`).textContent = "Guardando adjuntos…";
      payload.attachments = [];
      for (const draft of drafts) payload.attachments.push(await uploadAttachment(draft, payload.target));
      $(`${scope}-feedback`).textContent = "Enviando mensaje con adjuntos…";
    }
    const result = await post("/api/message", payload);
    sent.sending = false;
    if (result?.receipt === "unconfirmed") sentMessages.delete(payload.target);
    render();
    if (drafts?.length) {
      const remaining = (attachmentDrafts.get(key) || []).filter(item => !drafts.includes(item));
      if (remaining.length) attachmentDrafts.set(key, remaining);
      else attachmentDrafts.delete(key);
      const visibleTarget = scope === "task" ? officeLeader : selection;
      if (visibleTarget === payload.target) renderAttachments(scope, visibleTarget);
    }
    return result;
  } catch (error) {
    sentMessages.delete(payload.target);
    render();
    if (error.suggestionKey && isCurrent() && attachmentDrafts.get(key) === drafts) {
      suggestionButton.value = error.suggestionKey;
      suggestionButton.hidden = false;
    }
    throw error;
  } finally {
    if (confirmed) primary.disabled = false;
  }
}

const clearedLabels = {
  draft: "guardé el borrador que había en el campo (Claude lo devuelve después)",
  dialog: "cerré una pregunta abierta sin responderla",
  permission: "rechacé un permiso que estaba esperando (no se aprobó nada)",
  scroll: "salí del modo desplazamiento de tmux",
  "enter-retry": "tuve que confirmar el envío una segunda vez",
};

function receiptText(result, fallback) {
  if (!result?.receipt) return [fallback, ""];
  const notes = (result.cleared || []).map(key => clearedLabels[key]).filter(Boolean);
  const extra = notes.length ? ` Antes ${notes.join("; ")}.` : "";
  if (result.receipt === "received") return [`${engineName} lo recibió.` + extra, notes.some(n => n.startsWith("rechacé")) ? "warn" : ""];
  if (result.receipt === "queued") return ["En cola: Claude lo lee al terminar el paso actual." + extra, ""];
  return ["Lo mandé, pero Claude todavía no lo registró. Mirá el chat antes de reenviar." + extra, "warn"];
}

async function act(button, feedback, action, success) {
  if (button.disabled) return;
  button.disabled = true;
  feedback.textContent = "Enviando…";
  feedback.dataset.error = "false";
  delete feedback.dataset.tone;
  try {
    const result = await action();
    const [text, tone] = receiptText(result, success);
    feedback.textContent = text;
    if (tone) feedback.dataset.tone = tone;
    refresh();
  } catch (error) {
    feedback.dataset.error = "true";
    feedback.textContent = error.message || "No se pudo confirmar el envío.";
  } finally {
    button.disabled = false;
  }
}

$("start-leader").addEventListener("click", event => {
  act(event.target, $("task-feedback"), () => post("/api/start", {}), "Abriendo el orquestador…");
});
bindAttachments("task", () => officeLeader);
bindAttachments("reply", () => selection);
$("task-form").addEventListener("submit", event => {
  event.preventDefault();
  const input = $("task-message");
  if (!officeLeader || (!input.value.trim() && !attachmentDrafts.get(attachmentKey("task", officeLeader))?.length)) return;
  const payload = {kind: "task", target: officeLeader, message: input.value};
  const isCurrent = () => officeLeader === payload.target && input.value === payload.message;
  act(event.submitter, $("task-feedback"), async () => {
    const result = await sendOfficeMessage(payload, event.submitter, $("task-suggestion"), isCurrent);
    if (isCurrent() && result?.receipt !== "unconfirmed") input.value = "";
    return result;
  }, "Tarea enviada al orquestador.");
});
$("reply-form").addEventListener("submit", event => {
  event.preventDefault();
  const input = $("reply-message");
  if (!selection || (!input.value.trim() && !attachmentDrafts.get(attachmentKey("reply", selection))?.length)) return;
  const payload = {kind: replyKey ? "reply" : "message", target: selection, replyKey, message: input.value};
  const isCurrent = () => selection === payload.target && replyKey === payload.replyKey && input.value === payload.message;
  act(event.submitter, $("reply-feedback"), async () => {
    const result = await sendOfficeMessage(payload, event.submitter, $("reply-suggestion"), isCurrent);
    if (result?.receipt === "unconfirmed") return result;
    if (replyDrafts.get(payload.target) === payload.message) replyDrafts.delete(payload.target);
    if (isCurrent()) {
      input.value = "";
      replyKey = "";
      if (payload.kind === "reply") {
        $("reply-form").hidden = true;
        $("reply-help").hidden = true;
      }
    }
    return result;
  }, payload.kind === "reply" ? "Respuesta enviada al agente." : "Mensaje enviado a la sesión.");
});
$("task-message").addEventListener("input", () => { $("task-suggestion").hidden = true; });
$("reply-message").addEventListener("input", event => {
  $("reply-suggestion").hidden = true;
  if (event.target.value) replyDrafts.set(selection, event.target.value);
  else replyDrafts.delete(selection);
});
for (const [input, form] of [["task-message", "task-form"], ["reply-message", "reply-form"]]) {
  $(input).addEventListener("keydown", event => {
    if (event.key !== "Enter" || event.shiftKey || event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    const button = $(form).querySelector(".primary[type=submit]");
    if (!event.repeat && !button.disabled) $(form).requestSubmit(button);
  });
}

const closePrompts = {
  close: name => `¿Cerrar «${name}»? Podés volver a consultar su historial.`,
  force: name => `¿Forzar el cierre de «${name}»? Se puede interrumpir el trabajo que esté ejecutando.`,
  delete: name => `¿Eliminar «${name}»? La conversación se moverá a la carpeta de recuperación.`,
  dismiss: name => `¿Quitar «${name}» de la oficina? Su panel ya no existe; no se borra ninguna conversación.`,
};
document.querySelectorAll("[data-session-action]").forEach(button => {
  button.addEventListener("click", () => {
    const agent = agents.find(item => item.id === selection);
    const action = button.dataset.sessionAction;
    if (!agent || !window.confirm(closePrompts[action](agent.name))) return;
    act(button, $("session-feedback"), async () => {
      await post("/api/session", {target: agent.id, action});
      if (action === "delete") {
        replyDrafts.delete(agent.id);
        if (agent.id === selection) dialog.close();
      }
    }, action === "delete" ? "Sesión eliminada." : action === "dismiss" ? "Quitada de la oficina." : "Cierre solicitado.");
  });
});

$("inspect-permission").addEventListener("click", event => {
  const target = selection;
  act(event.target, $("permission-feedback"), async () => {
    const data = await post("/api/permission", {target, kind: "inspect"});
    if (selection !== target) return;
    permissionKey = data.key;
    $("permission-text").textContent = data.prompt;
    $("permission-box").hidden = false;
  }, "");
});
for (const [id, choice] of [["allow-once", "allow"], ["deny-permission", "deny"]]) {
  $(id).addEventListener("click", event => {
    const target = selection;
    act(event.target, $("permission-feedback"), async () => {
      await post("/api/permission", {target, kind: choice, key: permissionKey});
      if (selection === target) {
        permissionKey = "";
        $("permission-box").hidden = true;
      }
    }, choice === "allow" ? "Permiso enviado por esta vez." : "Permiso denegado.");
  });
}

$("close").addEventListener("click", () => dialog.close());
// The header menus float over the chat, so a tap anywhere else closes them.
dialog.addEventListener("pointerdown", event => {
  if (event.target.closest(".detail-menus")) return;
  for (const menu of dialog.querySelectorAll(".detail-menus details[open]")) menu.open = false;
});
function isBackdrop(event) {
  const modal = event.currentTarget;
  if (event.target !== modal) return false;
  const {left, right, top, bottom} = modal.getBoundingClientRect();
  return event.clientX < left || event.clientX >= right || event.clientY < top || event.clientY >= bottom;
}

for (const modal of [dialog, tmuxGuide]) {
  let pressedBackdrop = false;
  modal.addEventListener("pointerdown", event => { pressedBackdrop = isBackdrop(event); });
  modal.addEventListener("pointercancel", () => { pressedBackdrop = false; });
  modal.addEventListener("click", event => {
    if (pressedBackdrop && isBackdrop(event)) modal.close();
    pressedBackdrop = false;
  });
}

function tmuxCommand(label, command) {
  const row = element("div", "tmux-command");
  const copy = element("button", "secondary", "Copiar");
  copy.type = "button";
  copy.setAttribute("aria-label", `Copiar comando de ${label}`);
  copy.addEventListener("click", async () => {
    const status = $("tmux-status");
    try {
      await navigator.clipboard.writeText(command);
      status.textContent = "Comando copiado.";
    } catch {
      status.textContent = "Seleccioná el comando y copialo manualmente.";
    }
  });
  row.append(element("strong", "", label), element("code", "", command), copy);
  return row;
}

async function loadTmuxGuide() {
  const refreshButton = $("refresh-tmux");
  const status = $("tmux-status");
  if (refreshButton.disabled) return;
  refreshButton.disabled = true;
  status.textContent = "Cargando sesiones…";
  try {
    const response = await fetch("/api/tmux", {cache: "no-store", signal: AbortSignal.timeout(5000)});
    const data = await response.json();
    if (!response.ok) throw new Error(data.error);
    $("tmux-commands").replaceChildren(tmuxCommand("Listar sesiones", data.list), tmuxCommand("Listar paneles", data.panes));
    $("tmux-sessions").replaceChildren(...data.sessions.map(({name, command}) =>
      tmuxCommand(name === "web" ? "web · Servidor de la oficina" : name, command)));
    status.textContent = data.sessions.length ? "" : "No hay sesiones abiertas.";
  } catch {
    status.textContent = "No pude consultar las sesiones de tmux.";
  } finally {
    refreshButton.disabled = false;
  }
}

$("open-tmux-guide").addEventListener("click", () => {
  tmuxGuide.showModal();
  loadTmuxGuide();
});
$("close-tmux-guide").addEventListener("click", () => tmuxGuide.close());
$("refresh-tmux").addEventListener("click", loadTmuxGuide);
$("refresh").addEventListener("click", refresh);
async function copySessionCommand(id, feedback) {
  const command = agents.find(item => item.id === id)?.command;
  if (!command) return;
  try {
    await navigator.clipboard.writeText(command);
    $(feedback).textContent = "Comando copiado";
  } catch {
    $(feedback).textContent = command;
  }
}
$("copy").addEventListener("click", () => copySessionCommand(selection, "copy-feedback"));
$("copy-pm").addEventListener("click", () => copySessionCommand(officeLeader, "copy-pm-feedback"));
document.querySelectorAll("[data-filter]").forEach(button => {
  button.addEventListener("click", () => {
    filter = button.dataset.filter;
    document.querySelectorAll("[data-filter]").forEach(item => {
      item.setAttribute("aria-pressed", String(item === button));
    });
    render();
  });
});
function updateMapScale(zoom) {
  $("map-zoom-reset").textContent = `${Math.round(zoom * 100)} %`;
  $("map-zoom-out").disabled = zoom <= officeZoom.min;
  $("map-zoom-in").disabled = zoom >= officeZoom.max;
}
const officeMap = new OfficeMap($("workspace"), $("map-stage"), $("map-locate"), openAgent, updateMapScale);
$("map-zoom-out").addEventListener("click", () => officeMap.setZoom(officeMap.zoom - officeZoom.step));
$("map-zoom-in").addEventListener("click", () => officeMap.setZoom(officeMap.zoom + officeZoom.step));
$("map-zoom-reset").addEventListener("click", () => officeMap.setZoom(1, {reset: true}));
officeMap.setZoom(1, {reset: true});
render();
refresh();
setInterval(refresh, 4000);
setInterval(updateWorkClocks, 1000);

// TO-DO: the questions the owner has to answer; answers are stored in todo.json for the PM to read.
let todoItems = [];
let todoNotice = {};
let notifyingTodo = false;
let todoSuggestion = null;

function updateTodoNotice() {
  const status = todoNotice.statuses?.[officeLeader];
  const connected = officeLeader && $("connection").dataset.live === "true";
  const canNotify = Boolean(todoNotice.revision && connected && !status && !notifyingTodo);
  if (todoSuggestion && (todoSuggestion.target !== officeLeader || todoSuggestion.revision !== todoNotice.revision)) {
    todoSuggestion = null;
  }
  $("todo-notice").hidden = !todoItems.length;
  const button = $("todo-notify");
  button.disabled = !canNotify;
  button.textContent = notifyingTodo ? "Avisando…" : status === "sent" ? "PM avisado" : "Avisar al PM";
  $("todo-notify-suggestion").hidden = !canNotify || !todoSuggestion;
  $("todo-notice-help").textContent = status === "sending" ? "Aviso por confirmar en el chat del PM."
    : !todoNotice.revision ? "Disponible cuando estén todas respondidas."
    : !connected ? "El PM tiene que estar conectado." : "";
}

function acceptTodo(data) {
  todoItems = data.items || [];
  todoNotice = data.notice || {};
  renderTodo();
}

async function loadTodo() {
  try {
    const response = await fetch("/api/todo", {signal: AbortSignal.timeout(8000)});
    if (!response.ok) throw new Error("Error en TO-DO");
    acceptTodo(await response.json());
  } catch {
    todoNotice = {};
    $("todo-list").textContent = "No se pudo leer el TO-DO.";
    updateTodoNotice();
  }
}

async function answerTodo(id, payload, feedback) {
  feedback.textContent = "";
  try {
    acceptTodo(await post("/api/todo", {id, ...payload}));
    $("todo-status").dataset.error = "false";
    $("todo-status").textContent = payload.reopen ? "Pendiente reabierta." : "Respuesta guardada en el TO-DO.";
  } catch (error) {
    feedback.textContent = error.message;
  }
}

async function notifyTodo(confirmSuggestion) {
  if ($("todo-notify").disabled || (confirmSuggestion && !todoSuggestion)) return;
  const target = officeLeader;
  const revision = todoNotice.revision;
  const suggestionKey = confirmSuggestion ? todoSuggestion.key : undefined;
  const feedback = $("todo-status");
  notifyingTodo = true;
  todoSuggestion = null;
  feedback.dataset.error = "false";
  feedback.textContent = "";
  updateTodoNotice();
  try {
    acceptTodo(await post("/api/todo/notify", {target, revision, suggestionKey}));
    feedback.textContent = "Aviso enviado al PM.";
    refresh();
  } catch (error) {
    if (error.suggestionKey) todoSuggestion = {target, revision, key: error.suggestionKey};
    else loadTodo();
    feedback.dataset.error = "true";
    feedback.textContent = error.message || "No se pudo enviar el aviso al PM.";
  } finally {
    notifyingTodo = false;
    updateTodoNotice();
  }
}

function renderTodo() {
  const list = $("todo-list");
  const open = todoItems.filter(item => item.status !== "answered");
  const answered = todoItems.filter(item => item.status === "answered")
    .sort((a, b) => String(b.answeredAt || "").localeCompare(String(a.answeredAt || "")));
  $("todo-badge").textContent = String(open.length);
  $("todo-answered-count").textContent = String(answered.length);
  $("todo-resolved").hidden = answered.length === 0;
  if (!answered.length) $("todo-resolved").open = false;
  const drafts = new Map([...list.querySelectorAll("textarea")].map(box => [box.dataset.id, box.value]));
  const todoCard = item => {
    const card = element("article", `todo-item${item.status === "answered" ? " answered" : ""}`);
    card.append(element("h3", "", item.title), element("p", "todo-context", item.context));
    const feedback = element("p", "send-feedback");
    if (item.status === "answered") {
      const answer = element("div", "todo-answer");
      answer.append(element("strong", "", "Tu respuesta"), element("p", "", item.answer));
      const again = element("button", "secondary", "Reabrir");
      again.type = "button";
      again.addEventListener("click", () => answerTodo(item.id, {reopen: true}, feedback));
      card.append(answer, again, feedback);
      return card;
    }
    const box = element("textarea");
    box.dataset.id = item.id;
    box.rows = 2;
    box.maxLength = 2000;
    box.placeholder = "Escribí tu respuesta…";
    box.setAttribute("aria-label", `Tu respuesta a ${item.title}`);
    box.value = drafts.get(item.id) || "";
    const options = element("div", "todo-options");
    for (const option of item.options || []) {
      const choice = element("button", "secondary", option.label);
      if (option.recommended) choice.append(element("small", "todo-recommended", "Recomendada"));
      choice.type = "button";
      choice.addEventListener("click", () => { box.value = option.label; box.focus(); });
      options.append(choice);
    }
    const save = element("button", "primary", "Guardar respuesta");
    save.type = "button";
    save.addEventListener("click", () => answerTodo(item.id, {answer: box.value}, feedback));
    if (options.childElementCount) card.append(options);
    card.append(box, save, feedback);
    return card;
  };
  list.replaceChildren(...(open.length ? open.map(todoCard) : [element("p", "todo-empty", "Sin decisiones pendientes.")]));
  $("todo-answered").replaceChildren(...($("todo-resolved").open ? answered.map(todoCard) : []));
  updateTodoNotice();
}
$("todo-notify").addEventListener("click", () => notifyTodo(false));
$("todo-notify-suggestion").addEventListener("click", () => notifyTodo(true));
$("todo-resolved").addEventListener("toggle", renderTodo);
loadTodo();
setInterval(() => {
  if (!document.hidden && !$("todo-list").closest(".todo-panel").contains(document.activeElement)) loadTodo();
}, 30000);
