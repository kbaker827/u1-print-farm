"use strict";

const POLL_MS = 2000;
const SLOW_POLL_MS = 10000;
const CAMERA_MS = 5000;
const TOKEN_KEY = "u1farm.token";

const STATE_LABELS = {
  printing: "Printing", paused: "Paused", ready: "Ready", needs_clear: "Clear bed",
  error: "Error", offline: "Offline", disabled: "Disabled",
};
const FILTERS = [
  ["all", "All", () => true],
  ["printing", "Printing", (p) => p.farm_state === "printing" || p.farm_state === "paused"],
  ["needs_clear", "Needs clearing", (p) => p.farm_state === "needs_clear"],
  ["ready", "Ready", (p) => p.farm_state === "ready"],
  ["problems", "Problems", (p) => ["error", "offline"].includes(p.farm_state)],
];

const ui = {
  state: null,
  files: [],
  filter: "all",
  viewMode: new Map(), // printer id → "job" | "camera"
  cards: new Map(),
  editingPrinter: null,
  queueFile: null,
  dragJob: null,
};

const $ = (id) => document.getElementById(id);

/** Build an element. Children are nodes or strings (always inserted as text). */
function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === null || value === undefined || value === false) continue;
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (key === "class") node.className = value;
    else if (key === "style") node.style.cssText = value;
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

// API ---------------------------------------------------------------------

function token() { return localStorage.getItem(TOKEN_KEY) || ""; }

function authHeaders() {
  return token() ? { Authorization: `Bearer ${token()}` } : {};
}

async function api(path, { method = "GET", body, form } = {}) {
  const headers = authHeaders();
  let payload;
  if (form) payload = form;
  else if (body !== undefined) { headers["Content-Type"] = "application/json"; payload = JSON.stringify(body); }
  const resp = await fetch(path, { method, headers, body: payload });
  if (resp.status === 401) { askForToken(); throw new Error("Access token required"); }
  if (!resp.ok) {
    let detail = resp.statusText;
    try {
      const data = await resp.json();
      detail = Array.isArray(data.detail) ? data.detail.map((d) => d.msg).join("; ") : data.detail;
    } catch { /* not JSON */ }
    throw new Error(detail || `HTTP ${resp.status}`);
  }
  return resp.status === 204 ? null : resp.json();
}

function toast(message, isError = false) {
  const t = $("toast");
  t.textContent = message;
  t.classList.toggle("err", isError);
  t.classList.add("show");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => t.classList.remove("show"), 3500);
}

async function act(fn, success) {
  try {
    await fn();
    if (success) toast(success);
    await refresh();
  } catch (err) {
    toast(err.message, true);
  }
}

function askForToken() {
  const dialog = $("token-dialog");
  if (!dialog.open) dialog.showModal();
}

// Formatting ----------------------------------------------------------------

function duration(seconds) {
  if (seconds === null || seconds === undefined) return "–";
  const s = Math.max(0, Math.round(seconds));
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
  if (d) return `${d}d ${h}h`;
  if (h) return `${h}h ${String(m).padStart(2, "0")}m`;
  return `${m}m`;
}
function temp(h) {
  if (h.temperature === null || h.temperature === undefined) return "–";
  const t = Math.round(h.temperature);
  return h.target ? `${t}/${Math.round(h.target)}°` : `${t}°`;
}
function clock(ts) {
  return new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}
function dateTime(ts) {
  return ts ? new Date(ts * 1000).toLocaleString([], { dateStyle: "short", timeStyle: "short" }) : "–";
}
function bytes(n) {
  return n > 1e6 ? `${(n / 1e6).toFixed(1)} MB` : `${Math.ceil(n / 1e3)} kB`;
}
function swatch(color) {
  return el("i", { class: "swatch", style: color ? `background:${color}` : null });
}
function toolChips(tools) {
  return (tools || []).map((t) =>
    el("span", { class: "chip", title: `T${t.index}${t.grams ? ` · ${t.grams} g` : ""}` },
      swatch(t.color), `T${t.index} ${t.material || "?"}`));
}
// Images ------------------------------------------------------------------
// With an access token, images are fetched with it in a header and shown as
// blob URLs, so the token never appears in a URL, history or log.

const thumbCache = new Map(); // thumbnail URL → Promise of a blob URL

async function fetchImage(url) {
  const resp = await fetch(url, { headers: authHeaders() });
  if (resp.status === 401) askForToken();
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
  return URL.createObjectURL(await resp.blob());
}

function setImage(img, src) {
  const old = img.src;
  img.src = src;
  if (old.startsWith("blob:") && old !== src) URL.revokeObjectURL(old);
}

/** A thumbnail <img>; fetched once per file and kept. */
function thumbImg(fileId, cls) {
  const url = `/api/files/${fileId}/thumbnail`;
  const img = el("img", { class: cls, alt: "" });
  if (!token()) { img.src = url; return img; }
  if (!thumbCache.has(url)) {
    const pending = fetchImage(url);
    pending.catch(() => thumbCache.delete(url));
    thumbCache.set(url, pending);
  }
  thumbCache.get(url).then((src) => { img.src = src; }, () => {});
  return img;
}

/** Load the next camera frame into an <img>; the first failure shows the placeholder. */
function loadCamera(img, printerId) {
  const url = `/api/printers/${printerId}/snapshot?t=${Date.now()}`;
  const firstLoad = !img.getAttribute("src");
  if (!token()) {
    if (firstLoad) { img.src = url; return; }
    const next = new Image();
    next.onload = () => { img.src = next.src; };
    next.src = url;
    return;
  }
  fetchImage(url).then((src) => setImage(img, src), () => {
    if (firstLoad) img.dispatchEvent(new Event("error"));
  });
}

// Printers -------------------------------------------------------------------

function printerById(id) { return ui.state.printers.find((p) => p.id === id); }

function cardView(p, job) {
  const mode = ui.viewMode.get(p.id) || "job";
  const view = el("div", { class: "printer-view" });
  if (mode === "camera") {
    // The frame is loaded by renderPrinters, unless it keeps the card's previous one
    const img = el("img", { alt: `${p.name} camera`, "data-camera": p.id });
    img.addEventListener("error", () => {
      if (img.src.startsWith("blob:")) URL.revokeObjectURL(img.src);
      img.replaceWith(el("div", { class: "placeholder" }, "Camera not available"));
    }, { once: true });
    view.append(img);
  } else if (job && job.has_thumbnail) {
    view.append(thumbImg(job.file_id, "thumb"));
  } else {
    const active = ["printing", "paused"].includes(p.farm_state);
    let text = "No job";
    if (job) text = "No preview in this file";
    else if (active) text = "Started outside the farm";
    else if (p.farm_state === "needs_clear") text = "Waiting for the bed to be cleared";
    view.append(el("div", { class: "placeholder" }, text));
  }
  view.append(el("button", {
    class: "view-toggle", type: "button",
    onclick: () => { ui.viewMode.set(p.id, mode === "camera" ? "job" : "camera"); renderPrinters(true); },
  }, mode === "camera" ? "Show job" : "Camera"));
  return view;
}

function cardJob(p, job) {
  const s = p.status;
  if (!["printing", "paused"].includes(p.farm_state) && !job) return null;
  const pct = Math.round(s.progress * 100);
  const layers = s.total_layers ? `L ${s.current_layer ?? "?"}/${s.total_layers}` : "";
  return el("div", { class: "job-line" },
    el("div", { class: "job-name", title: job ? job.file_name : s.filename }, job ? job.file_name : (s.filename || "Print")),
    el("div", { class: "progress", role: "progressbar", "aria-valuenow": pct, "aria-valuemin": 0, "aria-valuemax": 100 },
      el("i", { style: `width:${pct}%` })),
    el("div", { class: "job-stats" },
      el("span", {}, `${pct}%`), el("span", {}, layers),
      el("span", {}, s.eta_seconds !== null ? `${duration(s.eta_seconds)} left` : `${duration(s.print_seconds)} in`)));
}

function cardCallout(p) {
  if (p.farm_state === "needs_clear") {
    return el("div", { class: "callout" }, "Remove the print, then mark the bed clear so this printer can take the next job.");
  }
  if (p.farm_state === "error") return el("div", { class: "callout err" }, p.status.message || `Klipper: ${p.status.klippy_state}`);
  if (p.farm_state === "offline" && p.status.error) return el("div", { class: "callout err" }, p.status.error);
  return null;
}

function cardActions(p) {
  const actions = el("div", { class: "printer-actions" });
  const button = (label, cls, fn, confirmText) => el("button", {
    class: `btn small ${cls}`, type: "button",
    onclick: () => { if (!confirmText || confirm(confirmText)) fn(); },
  }, label);
  const call = (action, msg) => () => act(() => api(`/api/printers/${p.id}/${action}`, { method: "POST" }), msg);
  const setClear = (clear) => () => act(
    () => api(`/api/printers/${p.id}/bed-clear`, { method: "POST", body: { clear } }),
    clear ? `${p.name} is ready for the next job` : null);

  if (p.farm_state === "printing") actions.append(button("Pause", "ghost", call("pause", "Pausing")));
  if (p.farm_state === "paused") actions.append(button("Resume", "", call("resume", "Resuming")));
  if (["printing", "paused"].includes(p.farm_state)) {
    actions.append(button("Cancel", "danger ghost", call("cancel", "Cancelling"), `Cancel the print on ${p.name}?`));
  }
  if (p.farm_state === "needs_clear") actions.append(button("Bed is clear", "go", setClear(true)));
  if (p.farm_state === "ready") actions.append(button("Bed not clear", "ghost", setClear(false)));
  if (["printing", "paused", "error"].includes(p.farm_state)) {
    actions.append(button("E-stop", "danger", call("estop", "Emergency stop sent"),
      `Emergency stop ${p.name}? Klipper will shut down and need a restart.`));
  }
  return actions;
}

function renderCard(p) {
  const job = p.job_id ? ui.state.active.find((j) => j.id === p.job_id) : null;
  const s = p.status;
  const slots = (s.slots.length ? s.slots : [0, 1, 2, 3].map((i) => ({ index: i }))).map((slot) =>
    el("div", { class: `slot${slot.loaded ? "" : " unloaded"}`, title: `T${slot.index}` },
      swatch(slot.loaded ? slot.color : null),
      el("span", {}, slot.loaded ? (slot.material || "?") : `T${slot.index} –`)));
  const temps = el("div", { class: "temps" },
    el("span", {}, "Bed ", el("b", {}, temp(s.bed))),
    s.nozzles.map((n, i) => el("span", {}, `T${i} `, el("b", {}, temp(n)))));

  return el("article", { class: "printer", "data-state": p.farm_state, "aria-label": p.name },
    el("div", { class: "printer-head" },
      el("div", {}, el("h3", {}, p.name), el("div", { class: "printer-host" }, p.host + (p.port !== 80 ? `:${p.port}` : ""))),
      el("div", {},
        el("span", { class: "badge" }, STATE_LABELS[p.farm_state] || p.farm_state),
        el("button", { class: "icon-btn", type: "button", title: `Edit ${p.name}`, "aria-label": `Edit ${p.name}`, onclick: () => openPrinterDialog(p) }, "⚙"))),
    cardView(p, job),
    cardJob(p, job),
    cardCallout(p),
    el("div", { class: "slots" }, slots),
    temps,
    cardActions(p));
}

function renderPrinters(force = false) {
  const grid = $("printer-grid");
  const pred = FILTERS.find((f) => f[0] === ui.filter)[2];
  const printers = ui.state.printers.filter(pred);
  $("no-printers").hidden = ui.state.printers.length > 0;
  const seen = new Set();
  for (const p of printers) {
    seen.add(p.id);
    // Keep a camera card's image until its own refresh, so it does not flicker
    const signature = JSON.stringify([p, ui.viewMode.get(p.id)]);
    const cached = ui.cards.get(p.id);
    if (!force && cached && cached.signature === signature && cached.node.isConnected) continue;
    // Do not swap a card out from under the pointer or keyboard focus unless its state changed
    const inUse = cached && cached.node.isConnected
      && (cached.node.matches(":hover") || cached.node.contains(document.activeElement));
    if (!force && inUse && cached.state === p.farm_state) continue;
    const node = renderCard(p);
    const oldImg = cached && cached.node.querySelector(".printer-view img[data-camera]");
    const newImg = node.querySelector(".printer-view img[data-camera]");
    if (oldImg && newImg && !force) {
      newImg.replaceWith(oldImg); // keep the current frame: no flicker, no extra fetch
    } else {
      if (oldImg && oldImg.src.startsWith("blob:")) URL.revokeObjectURL(oldImg.src);
      if (newImg) loadCamera(newImg, p.id);
    }
    ui.cards.set(p.id, { signature, node, state: p.farm_state });
  }
  grid.replaceChildren(...printers.map((p) => ui.cards.get(p.id).node));
  for (const id of ui.cards.keys()) if (!seen.has(id) && !printerById(id)) ui.cards.delete(id);
}

function refreshCameras() {
  for (const [id, mode] of ui.viewMode) {
    if (mode !== "camera") continue;
    const card = ui.cards.get(id);
    const img = card && card.node.querySelector(".printer-view img[data-camera]");
    if (img && img.getAttribute("src")) loadCamera(img, id);
  }
}

function renderTally() {
  const count = (fn) => ui.state.printers.filter(fn).length;
  const items = [
    ["printing", "Printing", count((p) => ["printing", "paused"].includes(p.farm_state))],
    ["needs", "Clear bed", count((p) => p.farm_state === "needs_clear")],
    ["ready", "Ready", count((p) => p.farm_state === "ready")],
    ["error", "Problems", count((p) => ["error", "offline"].includes(p.farm_state))],
    ["queued", "Queued", ui.state.queue.length],
  ];
  $("tally").replaceChildren(...items.map(([cls, label, n]) =>
    el("div", { class: cls }, el("dt", {}, label), el("dd", {}, n))));
}

function renderFilters() {
  $("filters").replaceChildren(...FILTERS.map(([key, label]) => el("button", {
    type: "button", role: "tab", "aria-selected": String(ui.filter === key),
    onclick: () => { ui.filter = key; renderFilters(); renderPrinters(); },
  }, label)));
}

// Queue, library, history ------------------------------------------------------

function targetSelect(job) {
  const select = el("select", {
    "aria-label": "Printer for this job", class: "small",
    onchange: () => act(() => api(`/api/jobs/${job.id}`, {
      method: "PATCH", body: { set_target: true, target_printer_id: select.value ? Number(select.value) : null },
    })),
  }, el("option", { value: "" }, "any printer"),
  ui.state.printers.map((p) => el("option", { value: p.id, selected: job.target_printer_id === p.id }, p.name)));
  return select;
}

function moveJob(jobId, beforeId) {
  return act(() => api(`/api/jobs/${jobId}`, { method: "PATCH", body: { move: true, before_job_id: beforeId } }));
}

function renderQueue() {
  const queue = ui.state.queue;
  $("queue-count").textContent = queue.length;
  $("queue-empty").hidden = queue.length > 0;
  $("queue").replaceChildren(...queue.map((job, i) => {
    const li = el("li", { draggable: "true", "data-id": job.id },
      job.has_thumbnail ? thumbImg(job.file_id, "mini-thumb") : el("div", { class: "mini-thumb" }),
      el("div", { class: "item-main" },
        el("div", { class: "item-name", title: job.file_name }, job.file_name),
        el("div", { class: "item-meta" },
          el("span", {}, duration(job.meta.estimated_seconds)),
          toolChips(job.meta.tools),
          targetSelect(job),
          job.fits.length ? null : el("span", { class: "warn" }, "no online printer has this filament"),
          job.last_error ? el("span", { class: "warn", title: job.last_error }, "last try failed") : null)),
      el("div", { class: "item-actions" },
        i > 0 ? el("button", { class: "icon-btn", type: "button", title: "Move to top", "aria-label": "Move to top",
          onclick: () => moveJob(job.id, queue[0].id) }, "⤒") : null,
        el("button", { class: "icon-btn", type: "button", title: "Remove from queue", "aria-label": "Remove from queue",
          onclick: () => act(() => api(`/api/jobs/${job.id}`, { method: "DELETE" })) }, "✕")));
    li.addEventListener("dragstart", () => { ui.dragJob = job.id; li.classList.add("dragging"); });
    li.addEventListener("dragend", () => { ui.dragJob = null; li.classList.remove("dragging"); });
    li.addEventListener("dragover", (e) => { e.preventDefault(); li.classList.add("drop-before"); });
    li.addEventListener("dragleave", () => li.classList.remove("drop-before"));
    li.addEventListener("drop", (e) => {
      e.preventDefault();
      li.classList.remove("drop-before");
      if (ui.dragJob && ui.dragJob !== job.id) moveJob(ui.dragJob, job.id);
    });
    return li;
  }));
}

function renderLibrary() {
  $("library").replaceChildren(...ui.files.map((f) => el("li", {},
    f.has_thumbnail ? thumbImg(f.id, "mini-thumb") : el("div", { class: "mini-thumb" }),
    el("div", { class: "item-main" },
      el("div", { class: "item-name", title: f.name }, f.name),
      el("div", { class: "item-meta" }, el("span", {}, bytes(f.size)), el("span", {}, duration(f.meta.estimated_seconds)), toolChips(f.meta.tools))),
    el("div", { class: "item-actions" },
      el("button", { class: "btn small", type: "button", onclick: () => openQueueDialog(f) }, "Queue"),
      el("button", { class: "icon-btn", type: "button", title: "Delete file", "aria-label": `Delete ${f.name}`,
        onclick: () => confirm(`Delete ${f.name}?`) && act(() => api(`/api/files/${f.id}`, { method: "DELETE" }).then(loadSlow), "File deleted") }, "✕")))));
  if (!ui.files.length) $("library").append(el("li", { class: "muted small", style: "display:block" }, "No files yet."));
}

function renderEvents() {
  $("events").replaceChildren(...ui.state.events.slice(0, 25).map((e) =>
    el("li", { class: `k-${e.kind}` }, el("time", {}, clock(e.time)), el("span", {}, e.message))));
}

function renderHistory(rows) {
  const names = new Map(ui.state ? ui.state.printers.map((p) => [p.id, p.name]) : []);
  $("history").replaceChildren(...rows.map((j) => el("tr", {},
    el("td", {}, j.file_name),
    el("td", {}, names.get(j.printer_id) || "–"),
    el("td", {}, el("span", { class: `result ${j.status}`, title: j.last_error || "" }, j.status)),
    el("td", { class: "num" }, dateTime(j.started_at)),
    el("td", { class: "num" }, j.started_at && j.finished_at ? duration(j.finished_at - j.started_at) : "–"),
    el("td", {}, el("button", { class: "btn small ghost", type: "button",
      onclick: () => act(() => api(`/api/jobs/${j.id}/requeue`, { method: "POST" }).then(loadSlow), "Back in the queue") }, "Print again")))));
  if (!rows.length) $("history").append(el("tr", {}, el("td", { colspan: 6, class: "muted" }, "Finished prints show up here.")));
}

// Dialogs ---------------------------------------------------------------------

function openPrinterDialog(p = null) {
  ui.editingPrinter = p;
  const form = $("printer-form");
  form.reset();
  $("printer-dialog-title").textContent = p ? `Edit ${p.name}` : "Add printer";
  $("delete-printer").hidden = !p;
  $("enabled-row").hidden = !p;
  $("printer-error").textContent = "";
  if (p) {
    form.name.value = p.name; form.host.value = p.host; form.port.value = p.port;
    form.enabled.checked = p.enabled;
    form.api_key.placeholder = p.has_api_key ? "saved – leave blank to keep" : "only if set on the printer";
  }
  $("printer-dialog").showModal();
}

async function savePrinter(e) {
  if (e.submitter?.value !== "save") return;
  e.preventDefault();
  const form = $("printer-form");
  const body = { name: form.name.value, host: form.host.value, port: Number(form.port.value) || 80 };
  if (form.api_key.value) body.api_key = form.api_key.value;
  try {
    if (ui.editingPrinter) {
      body.enabled = form.enabled.checked;
      await api(`/api/printers/${ui.editingPrinter.id}`, { method: "PATCH", body });
    } else {
      await api("/api/printers", { method: "POST", body });
    }
    $("printer-dialog").close();
    toast("Printer saved");
    await refresh();
  } catch (err) {
    $("printer-error").textContent = err.message;
  }
}

function openQueueDialog(file) {
  ui.queueFile = file;
  const form = $("queue-form");
  form.reset();
  $("queue-error").textContent = "";
  $("queue-file-name").textContent = file.name;
  form.target.replaceChildren(el("option", { value: "" }, "Any printer that fits"),
    ...ui.state.printers.map((p) => el("option", { value: p.id }, p.name)));
  $("queue-dialog").showModal();
}

async function saveQueue(e) {
  if (e.submitter?.value !== "save") return;
  e.preventDefault();
  const form = $("queue-form");
  try {
    await api("/api/jobs", { method: "POST", body: {
      file_id: ui.queueFile.id, copies: Number(form.copies.value) || 1,
      target_printer_id: form.target.value ? Number(form.target.value) : null,
    } });
    $("queue-dialog").close();
    toast("Queued");
    await refresh();
  } catch (err) {
    $("queue-error").textContent = err.message;
  }
}

async function uploadFiles(files) {
  const progress = $("upload-progress");
  for (const file of files) {
    progress.hidden = false;
    progress.textContent = `Uploading ${file.name}…`;
    const form = new FormData();
    form.append("file", file);
    try {
      const row = await api("/api/files", { method: "POST", form });
      toast(`${row.name} uploaded`);
      await loadSlow();
      openQueueDialog(row);
    } catch (err) {
      toast(`${file.name}: ${err.message}`, true);
    }
  }
  progress.hidden = true;
}

// Loading ---------------------------------------------------------------------

async function refresh() {
  ui.state = await api("/api/state");
  $("auto-dispatch").checked = ui.state.settings.auto_dispatch;
  renderTally();
  renderPrinters();
  renderQueue();
  renderEvents();
}

async function loadSlow() {
  const [files, history] = await Promise.all([api("/api/files"), api("/api/history?limit=50")]);
  ui.files = files;
  renderLibrary();
  renderHistory(history);
}

function wireUp() {
  $("open-add-printer").addEventListener("click", () => openPrinterDialog());
  document.querySelector("[data-open=add-printer]").addEventListener("click", () => openPrinterDialog());
  $("printer-form").addEventListener("submit", savePrinter);
  $("queue-form").addEventListener("submit", saveQueue);
  $("delete-printer").addEventListener("click", () => {
    const p = ui.editingPrinter;
    if (p && confirm(`Remove ${p.name} from the farm?`)) {
      $("printer-dialog").close();
      act(() => api(`/api/printers/${p.id}`, { method: "DELETE" }), "Printer removed");
    }
  });
  $("auto-dispatch").addEventListener("change", (e) =>
    act(() => api("/api/settings", { method: "PATCH", body: { auto_dispatch: e.target.checked } }),
      e.target.checked ? "Auto-dispatch on" : "Auto-dispatch off"));
  $("dispatch-now").addEventListener("click", () => act(() => api("/api/dispatch", { method: "POST" })));
  $("clear-history").addEventListener("click", () =>
    confirm("Clear all finished jobs from the history?") && act(() => api("/api/history", { method: "DELETE" }).then(loadSlow)));

  $("open-settings").addEventListener("click", () => {
    const form = $("settings-form");
    form.auto_dispatch.checked = ui.state.settings.auto_dispatch;
    form.match_materials.checked = ui.state.settings.match_materials;
    $("settings-dialog").showModal();
  });
  $("settings-form").addEventListener("submit", (e) => {
    if (e.submitter?.value !== "save") return;
    const form = e.target;
    act(() => api("/api/settings", { method: "PATCH", body: {
      auto_dispatch: form.auto_dispatch.checked, match_materials: form.match_materials.checked,
    } }), "Settings saved");
  });
  $("token-form").addEventListener("submit", (e) => {
    localStorage.setItem(TOKEN_KEY, e.target.token.value);
    start();
  });

  const drop = $("dropzone");
  $("file-input").addEventListener("change", (e) => { uploadFiles([...e.target.files]); e.target.value = ""; });
  drop.addEventListener("dragover", (e) => { if (e.dataTransfer.types.includes("Files")) { e.preventDefault(); drop.classList.add("over"); } });
  drop.addEventListener("dragleave", () => drop.classList.remove("over"));
  drop.addEventListener("drop", (e) => { e.preventDefault(); drop.classList.remove("over"); uploadFiles([...e.dataTransfer.files]); });
}

let timers = [];
async function start() {
  timers.forEach(clearInterval);
  timers = [];
  try {
    const info = await fetch("/api/info").then((r) => r.json());
    $("version").textContent = `U1 Farm ${info.version}`;
    if (info.token_required && !token()) { askForToken(); return; }
    await refresh();
    await loadSlow();
  } catch (err) {
    toast(err.message, true);
  }
  timers.push(setInterval(() => refresh().catch((err) => toast(err.message, true)), POLL_MS));
  timers.push(setInterval(() => loadSlow().catch(() => {}), SLOW_POLL_MS));
  timers.push(setInterval(refreshCameras, CAMERA_MS));
}

renderFilters();
wireUp();
start();
