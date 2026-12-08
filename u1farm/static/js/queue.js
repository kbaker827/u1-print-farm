// Queue, library, activity and history.

import { act, api, authHeaders } from "./api.js";
import { $, bytes, clock, dateTime, duration, el, toast, toolChips } from "./dom.js";
import { thumbImg } from "./images.js";
import { allGroups, ui } from "./state.js";

const PRIORITIES = [[1, "High"], [0, "Normal"], [-1, "Low"]];

let openQueueDialog = () => {};
export function setQueueDialogOpener(fn) { openQueueDialog = fn; }

/** The value of a target <select>: "", "p:<printer id>" or "g:<group>". */
export function targetValue(job) {
  if (job.target_printer_id) return `p:${job.target_printer_id}`;
  if (job.target_tag) return `g:${job.target_tag}`;
  return "";
}

export function parseTarget(value) {
  if (value.startsWith("p:")) return { target_printer_id: Number(value.slice(2)), target_tag: null };
  if (value.startsWith("g:")) return { target_printer_id: null, target_tag: value.slice(2) };
  return { target_printer_id: null, target_tag: null };
}

export function targetOptions(selected, anyLabel) {
  const groups = allGroups();
  const options = [el("option", { value: "" }, anyLabel)];
  if (groups.length) {
    options.push(el("optgroup", { label: "Group" },
      groups.map((g) => el("option", { value: `g:${g}`, selected: selected === `g:${g}` }, g))));
  }
  options.push(el("optgroup", { label: "Printer" },
    ui.state.printers.map((p) => el("option", { value: `p:${p.id}`, selected: selected === `p:${p.id}` }, p.name))));
  return options;
}

function patchJob(job, body) {
  return act(() => api(`/api/jobs/${job.id}`, { method: "PATCH", body }));
}

/** Move a job before another (taking its priority), or to the end with the given priority. */
function moveJob(jobId, beforeId, endPriority) {
  const body = { move: true, before_job_id: beforeId };
  if (beforeId === null && endPriority !== undefined) body.priority = endPriority;
  return act(() => api(`/api/jobs/${jobId}`, { method: "PATCH", body }));
}

/**
 * Move a job below the next one. It takes the next job's priority (it cannot
 * sit among lower ones otherwise), but must not drop further: before the job
 * after next only when that one has the same priority, else at the end of the
 * next job's priority group.
 */
function moveDown(queue, i) {
  const next = queue[i + 1];
  const after = queue[i + 2];
  const sameGroup = after && after.priority === next.priority;
  return moveJob(queue[i].id, sameGroup ? after.id : null, next.priority);
}

function jobControls(job, i, queue) {
  const label = job.file_name;
  const target = el("select", {
    class: "small", "aria-label": `Printer for ${label}`,
    onchange: (e) => patchJob(job, { set_target: true, ...parseTarget(e.target.value) }),
  }, targetOptions(targetValue(job), "any printer"));
  const priority = el("select", {
    class: `small prio p${job.priority}`, "aria-label": `Priority of ${label}`,
    onchange: (e) => patchJob(job, { priority: Number(e.target.value) }),
  }, PRIORITIES.map(([v, name]) => el("option", { value: v, selected: job.priority === v }, name)));
  const icon = (key, glyph, title, fn) => el("button", {
    class: "icon-btn", type: "button", "data-key": key, title, "aria-label": `${title}: ${label}`, onclick: fn,
  }, glyph);
  return {
    selects: [priority, target],
    buttons: [
      i > 0 ? icon("up", "↑", "Move up", () => moveJob(job.id, queue[i - 1].id)) : null,
      i < queue.length - 1 ? icon("down", "↓", "Move down", () => moveDown(queue, i)) : null,
      job.held
        ? icon("hold", "▶", "Release (let it print)", () => patchJob(job, { held: false }))
        : icon("hold", "⏸", "Hold (keep it queued, do not print yet)", () => patchJob(job, { held: true })),
      icon("remove", "✕", "Remove from queue", () => act(() => api(`/api/jobs/${job.id}`, { method: "DELETE" }))),
    ],
  };
}

function clearDropMarks() {
  for (const li of $("queue").querySelectorAll(".drop-before")) li.classList.remove("drop-before");
  $("queue").classList.remove("drop-end");
}

let queueSignature = "";

export function renderQueue() {
  const queue = ui.state.queue;
  // Rebuilt only when something changed, and never mid-drag: a rebuild would
  // swallow a click or a drag that is under way
  const signature = JSON.stringify([queue, ui.state.printers.map((p) => [p.id, p.name, p.tags])]);
  if (signature === queueSignature || ui.dragJob) return;
  queueSignature = signature;
  const allHeld = queue.length > 0 && queue.every((j) => j.held);
  $("hold-all").textContent = allHeld ? "Release all" : "Hold all";
  $("hold-all").hidden = $("clear-queue").hidden = queue.length === 0;
  const focusKey = $("queue").contains(document.activeElement)
    ? `${document.activeElement.closest("li")?.dataset.id}:${document.activeElement.dataset.key}` : null;
  $("queue-count").textContent = queue.length;
  const waiting = queue.filter((j) => !j.held);
  const total = waiting.reduce((sum, j) => sum + (j.meta.estimated_seconds || 0), 0);
  $("queue-time").textContent = total ? `${duration(total)} of printing` : "";
  $("queue-time").title = waiting.length < queue.length ? "Held jobs are not counted" : "";
  $("queue-empty").hidden = queue.length > 0;
  $("queue").replaceChildren(...queue.map((job, i) => {
    const { selects, buttons } = jobControls(job, i, queue);
    const li = el("li", { draggable: "true", "data-id": job.id, class: job.held ? "is-held" : null },
      job.has_thumbnail ? thumbImg(job.file_id, "mini-thumb") : el("div", { class: "mini-thumb" }),
      el("div", { class: "item-main" },
        el("div", { class: "item-name", title: job.file_name }, job.file_name),
        el("div", { class: "item-meta" },
          el("span", {}, duration(job.meta.estimated_seconds)),
          toolChips(job.meta.tools),
          job.held ? el("span", { class: "held" }, "on hold") : null,
          job.fits.length ? null : el("span", { class: "warn" }, "no online printer fits this job"),
          job.last_error ? el("span", { class: "warn", title: job.last_error }, "last try failed") : null),
        el("div", { class: "item-meta" }, selects)),
      el("div", { class: "item-actions" }, buttons));
    li.addEventListener("dragstart", (e) => {
      ui.dragJob = job.id;
      li.classList.add("dragging");
      e.dataTransfer.effectAllowed = "move";
    });
    li.addEventListener("dragend", () => { ui.dragJob = null; li.classList.remove("dragging"); clearDropMarks(); });
    li.addEventListener("dragover", (e) => {
      if (!ui.dragJob) return;
      e.preventDefault();
      e.stopPropagation();
      if (!li.classList.contains("drop-before")) { clearDropMarks(); li.classList.add("drop-before"); }
    });
    li.addEventListener("drop", (e) => {
      e.preventDefault();
      e.stopPropagation();
      clearDropMarks();
      if (ui.dragJob && ui.dragJob !== job.id) moveJob(ui.dragJob, job.id);
    });
    return li;
  }));
  if (focusKey) {
    const [id, key] = focusKey.split(":");
    $("queue").querySelector(`li[data-id="${id}"] [data-key="${key}"]`)?.focus();
  }
}

/** Dropping below the last job moves the dragged one to the end. */
export function wireQueueDrop() {
  const list = $("queue");
  list.addEventListener("dragover", (e) => {
    if (!ui.dragJob) return;
    e.preventDefault();
    clearDropMarks();
    list.classList.add("drop-end");
  });
  list.addEventListener("dragleave", (e) => { if (!list.contains(e.relatedTarget)) clearDropMarks(); });
  list.addEventListener("drop", (e) => {
    if (!ui.dragJob) return;
    e.preventDefault();
    clearDropMarks();
    moveJob(ui.dragJob, null, ui.state.queue.at(-1)?.priority);
  });
}

export function renderLibrary() {
  $("library").replaceChildren(...ui.files.map((f) => el("li", {},
    f.has_thumbnail ? thumbImg(f.id, "mini-thumb") : el("div", { class: "mini-thumb" }),
    el("div", { class: "item-main" },
      el("div", { class: "item-name", title: f.name }, f.name),
      el("div", { class: "item-meta" }, el("span", {}, bytes(f.size)), el("span", {}, duration(f.meta.estimated_seconds)), toolChips(f.meta.tools))),
    el("div", { class: "item-actions" },
      el("button", { class: "btn small", type: "button", "aria-label": `Queue ${f.name}`, onclick: () => openQueueDialog([f]) }, "Queue"),
      el("button", { class: "icon-btn", type: "button", title: "Delete file", "aria-label": `Delete ${f.name}`,
        onclick: () => confirm(`Delete ${f.name}?`) && act(() => api(`/api/files/${f.id}`, { method: "DELETE" }), "File deleted", { slow: true }) }, "✕")))));
  if (!ui.files.length) $("library").append(el("li", { class: "muted small", style: "display:block" }, "No files yet."));
}

export function renderEvents() {
  $("events").replaceChildren(...ui.state.events.slice(0, 25).map((e) =>
    el("li", { class: `k-${e.kind}` }, el("time", {}, clock(e.time)), el("span", {}, e.message))));
}

export function renderHistory(rows) {
  const names = new Map(ui.state ? ui.state.printers.map((p) => [p.id, p.name]) : []);
  $("history").replaceChildren(...rows.map((j) => el("tr", {},
    el("td", { class: "file" }, j.file_name),
    el("td", {}, names.get(j.printer_id) || "–"),
    el("td", {}, el("span", { class: `result ${j.status}`, title: j.last_error || "" }, j.status),
      j.last_error && j.status !== "done" ? el("div", { class: "muted small" }, j.last_error) : null),
    el("td", { class: "num" }, dateTime(j.started_at)),
    el("td", { class: "num" }, j.started_at && j.finished_at ? duration(j.finished_at - j.started_at) : "–"),
    el("td", { class: "num" }, j.filament_grams ? `${j.filament_grams} g` : "–"),
    el("td", {}, j.file_deleted
      ? el("span", { class: "muted small", title: "Upload the file again to print it" }, "file deleted")
      : el("button", { class: "btn small ghost", type: "button", "aria-label": `Print ${j.file_name} again`,
        onclick: () => act(() => api(`/api/jobs/${j.id}/requeue`, { method: "POST" }), "Back in the queue", { slow: true }) }, "Print again")))));
  if (!rows.length) $("history").append(el("tr", {}, el("td", { colspan: 7, class: "muted" }, "Finished prints show up here.")));
}

/** Download the history as CSV. Fetched with the token in a header, never in a URL. */
export async function exportHistory() {
  const resp = await fetch("/api/history.csv", { headers: authHeaders(), cache: "no-store" });
  if (!resp.ok) { toast(`Export failed: HTTP ${resp.status}`, true); return; }
  const name = /filename="([^"]+)"/.exec(resp.headers.get("content-disposition") || "")?.[1] || "u1farm-history.csv";
  const url = URL.createObjectURL(await resp.blob());
  const link = el("a", { href: url, download: name });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}

/** Hold every queued job, or release them all when all are held. */
export function holdAll() {
  const held = !ui.state.queue.every((j) => j.held);
  return act(() => api("/api/queue/hold", { method: "POST", body: { held } }),
    held ? "Queue held: nothing new is sent" : "Queue released");
}

export function clearQueue() {
  const n = ui.state.queue.length;
  if (!n || !confirm(`Remove all ${n} queued jobs? Prints already running carry on.`)) return undefined;
  return act(() => api("/api/queue", { method: "DELETE" }), "Queue cleared");
}
