// Printer cards, the summary tally and the filters.

import { act, api } from "./api.js";
import { $, clock, duration, el, swatch, temp } from "./dom.js";
import { disposeCard, loadCamera, thumbImg } from "./images.js";
import { STATE_LABELS, allGroups, printerById, ui } from "./state.js";

const ACTIVE = ["printing", "paused"];
const FILTERS = [
  ["all", "All", () => true],
  ["printing", "Printing", (p) => ACTIVE.includes(p.farm_state)],
  ["needs_clear", "Needs clearing", (p) => p.farm_state === "needs_clear"],
  ["ready", "Ready", (p) => p.farm_state === "ready"],
  ["problems", "Problems", (p) => ["error", "offline"].includes(p.farm_state)],
];

let openPrinterDialog = () => {};
export function setPrinterDialogOpener(fn) { openPrinterDialog = fn; }

function cardView(p, job) {
  const mode = ui.viewMode.get(p.id) || "job";
  const view = el("div", { class: "printer-view" });
  if (mode === "camera") {
    const img = el("img", { alt: `${p.name} camera`, "data-camera": p.id });
    img.addEventListener("error", () => {
      if (img.src.startsWith("blob:")) URL.revokeObjectURL(img.src);
      img.replaceWith(el("div", { class: "placeholder" }, "Camera not available"));
    }, { once: true });
    view.append(img);
  } else if (job && job.has_thumbnail) {
    view.append(thumbImg(job.file_id, "thumb"));
  } else {
    let text = "No job";
    if (job) text = "No preview in this file";
    else if (ACTIVE.includes(p.farm_state)) text = "Started outside the farm";
    else if (p.farm_state === "needs_clear") text = "Waiting for the bed to be cleared";
    view.append(el("div", { class: "placeholder" }, text));
  }
  view.append(el("button", {
    class: "view-toggle", type: "button", "data-key": "view",
    onclick: () => { ui.viewMode.set(p.id, mode === "camera" ? "job" : "camera"); renderPrinters(true); },
  }, mode === "camera" ? "Show job" : "Camera"));
  return view;
}

function cardJob(p, job) {
  const s = p.status;
  if (!ACTIVE.includes(p.farm_state) && !job) return null;
  const pct = Math.round(s.progress * 100);
  const name = job ? job.file_name : (s.filename || "Print");
  const layers = s.total_layers ? `L ${s.current_layer ?? "?"}/${s.total_layers}` : "";
  const time = s.eta_seconds !== null
    ? `${duration(s.eta_seconds)} left · done ~${clock(Date.now() / 1000 + s.eta_seconds)}`
    : `${duration(s.print_seconds)} in`;
  return el("div", { class: "job-line" },
    el("div", { class: "job-name", title: name }, name),
    el("div", { class: "progress", role: "progressbar", "aria-label": `${name} progress`,
      "aria-valuenow": pct, "aria-valuemin": 0, "aria-valuemax": 100 },
    el("i", { style: `width:${pct}%` })),
    el("div", { class: "job-stats" }, el("span", {}, `${pct}%`), el("span", {}, layers), el("span", {}, time)));
}

function cardCallout(p) {
  if (p.farm_state === "needs_clear") {
    return el("div", { class: "callout" }, "Remove the print, then mark the bed clear so this printer can take the next job.");
  }
  if (p.farm_state === "error") return el("div", { class: "callout err" }, p.status.message || `Klipper: ${p.status.klippy_state}`);
  if (p.farm_state === "offline" && p.status.error) return el("div", { class: "callout err" }, p.status.error);
  if (p.maintenance?.due) {
    return el("div", { class: "callout service" },
      el("span", {}, `Service due: ${p.maintenance.hours} print hours since the last one.`),
      el("button", { class: "btn small ghost", type: "button", "data-key": "serviced",
        onclick: () => confirm(`Mark ${p.name} as serviced? Print hours are counted from now.`) &&
          act(() => api(`/api/printers/${p.id}/maintenance-done`, { method: "POST" }), `${p.name} serviced`) },
      "Done"));
  }
  return null;
}

function cardActions(p) {
  const actions = el("div", { class: "printer-actions" });
  const button = (key, label, cls, fn, confirmText) => el("button", {
    class: `btn small ${cls}`, type: "button", "data-key": key,
    onclick: () => { if (!confirmText || confirm(confirmText)) fn(); },
  }, label);
  const call = (action, msg) => () => act(() => api(`/api/printers/${p.id}/${action}`, { method: "POST" }), msg);
  const setClear = (clear) => () => act(
    () => api(`/api/printers/${p.id}/bed-clear`, { method: "POST", body: { clear } }),
    clear ? `${p.name} is ready for the next job` : null);

  if (p.farm_state === "printing") actions.append(button("pause", "Pause", "ghost", call("pause", "Pausing")));
  if (p.farm_state === "paused") actions.append(button("resume", "Resume", "", call("resume", "Resuming")));
  if (ACTIVE.includes(p.farm_state)) {
    actions.append(button("cancel", "Cancel", "danger ghost", call("cancel", "Cancelling"), `Cancel the print on ${p.name}?`));
  }
  if (p.farm_state === "needs_clear") actions.append(button("clear", "Bed is clear", "go", setClear(true)));
  if (p.farm_state === "ready") actions.append(button("unclear", "Bed not clear", "ghost", setClear(false)));
  if ([...ACTIVE, "error"].includes(p.farm_state)) {
    actions.append(button("estop", "E-stop", "danger", call("estop", "Emergency stop sent"),
      `Emergency stop ${p.name}? Klipper will shut down and need a restart.`));
  }
  if (p.farm_state === "error") {
    actions.append(button("restart", "Restart Klipper", "", call("restart", "Restarting Klipper"),
      `Restart Klipper on ${p.name}? Check the printer first: a print that was running is not resumed.`));
  }
  return actions;
}

function renderCard(p) {
  const job = p.job_id ? ui.state.active.find((j) => j.id === p.job_id) : null;
  const s = p.status;
  const slots = (s.slots.length ? s.slots : [0, 1, 2, 3].map((i) => ({ index: i }))).map((slot) =>
    el("div", { class: `slot${slot.loaded ? "" : " unloaded"}`, title: `T${slot.index}${p.spools?.[slot.index] ? ` · spool #${p.spools[slot.index]}` : ""}` },
      swatch(slot.loaded ? slot.color : null),
      el("span", {}, slot.loaded ? (slot.material || "?") : `T${slot.index} –`)));
  const temps = el("div", { class: "temps" },
    el("span", {}, "Bed ", el("b", {}, temp(s.bed))),
    s.nozzles.map((n, i) => el("span", {}, `T${i} `, el("b", {}, temp(n)))));
  const host = p.host.includes(":") ? `[${p.host}]` : p.host;

  return el("article", {
    class: "printer", "data-state": p.farm_state, "aria-label": `${p.name}: ${STATE_LABELS[p.farm_state] || p.farm_state}`,
    onpointerdown: () => { ui.pressedCard = p.id; },
  },
  el("div", { class: "printer-head" },
    el("div", {},
      el("h3", {}, p.name),
      el("div", { class: "printer-host" }, host + (p.port !== 80 ? `:${p.port}` : "")),
      p.tags.length || !p.enabled ? el("div", { class: "tags" },
        p.enabled ? null : el("span", { class: "tag off", title: "Gets no new jobs" }, "disabled"),
        p.tags.map((t) => el("span", { class: "tag" }, t))) : null),
    el("div", { class: "printer-head-side" },
      el("span", { class: "badge" }, STATE_LABELS[p.farm_state] || p.farm_state),
      el("button", { class: "icon-btn", type: "button", "data-key": "edit", "data-edit": p.id,
        title: `Edit ${p.name}`, "aria-label": `Edit ${p.name}`, onclick: () => openPrinterDialog(p) }, "⚙"))),
  cardView(p, job),
  cardJob(p, job),
  cardCallout(p),
  el("div", { class: "slots" }, slots),
  temps,
  cardActions(p));
}

function visiblePrinters() {
  const pred = FILTERS.find((f) => f[0] === ui.filter)[2];
  return ui.state.printers.filter((p) => pred(p) && (!ui.group || p.tags.includes(ui.group)));
}

/** Swap a card for a fresh one, keeping keyboard focus on the same control. */
function replaceCard(p, cached, force) {
  const node = renderCard(p);
  const oldImg = cached && cached.node.querySelector("img[data-camera]");
  const newImg = node.querySelector("img[data-camera]");
  if (oldImg && newImg && !force && oldImg.getAttribute("src")) {
    newImg.replaceWith(oldImg); // keep the current frame: no flicker, no extra fetch
  } else if (newImg) {
    loadCamera(newImg, p.id);
  }
  if (cached) {
    const focusKey = cached.node.contains(document.activeElement) && document.activeElement.dataset.key;
    if (cached.node.isConnected) cached.node.replaceWith(node);
    if (!(oldImg && newImg && !force)) disposeCard(cached.node);
    if (focusKey) node.querySelector(`[data-key="${focusKey}"]`)?.focus();
  }
  return node;
}

export function renderPrinters(force = false) {
  const printers = visiblePrinters();
  $("no-printers").hidden = ui.state.printers.length > 0;
  $("no-match").hidden = !(ui.state.printers.length > 0 && printers.length === 0);
  for (const p of printers) {
    const signature = JSON.stringify([p, ui.viewMode.get(p.id), ui.state.active.find((j) => j.id === p.job_id)]);
    const cached = ui.cards.get(p.id);
    if (!force && cached && cached.signature === signature) continue;
    if (!force && cached && ui.pressedCard === p.id) continue; // the next poll catches up
    ui.cards.set(p.id, { signature, node: replaceCard(p, cached, force) });
  }
  const grid = $("printer-grid");
  const nodes = printers.map((p) => ui.cards.get(p.id).node);
  if (nodes.length !== grid.children.length || nodes.some((n, i) => grid.children[i] !== n)) {
    grid.replaceChildren(...nodes);
  }
  for (const [id, card] of ui.cards) {
    if (!printerById(id)) {
      disposeCard(card.node);
      ui.cards.delete(id);
      ui.viewMode.delete(id);
    }
  }
}

export function releasePressedCard() {
  if (ui.pressedCard === null) return;
  ui.pressedCard = null;
  if (ui.state) setTimeout(() => renderPrinters(), 0); // after the click has been handled
}

export function refreshCameras() {
  for (const [id, mode] of ui.viewMode) {
    if (mode !== "camera") continue;
    const img = ui.cards.get(id)?.node.querySelector("img[data-camera]");
    if (img && img.isConnected && img.getAttribute("src")) loadCamera(img, id);
  }
}

export function renderTally() {
  const count = (fn) => ui.state.printers.filter(fn).length;
  const items = [
    ["printing", "Printing", count((p) => ACTIVE.includes(p.farm_state))],
    ["needs", "Clear bed", count((p) => p.farm_state === "needs_clear")],
    ["ready", "Ready", count((p) => p.farm_state === "ready")],
    ["error", "Problems", count((p) => ["error", "offline"].includes(p.farm_state))],
    ["queued", "Queued", ui.state.queue.length],
  ];
  $("tally").replaceChildren(...items.map(([cls, label, n]) =>
    el("div", { class: cls }, el("dt", {}, label), el("dd", {}, n))));
  const needs = items[1][2];
  const bulk = $("clear-all");
  bulk.hidden = needs < 2;
  bulk.textContent = `Mark ${needs} beds clear`;
}

export function renderFilters() {
  const box = $("filters");
  if (!box.children.length) {
    box.append(...FILTERS.map(([key, label]) => el("button", {
      type: "button", "data-filter": key, "aria-pressed": String(ui.filter === key),
      onclick: () => {
        ui.filter = key;
        for (const b of box.children) b.setAttribute("aria-pressed", String(b.dataset.filter === key));
        renderPrinters();
      },
    }, label)));
  }
  renderGroupFilter();
}

function renderGroupFilter() {
  const select = $("group-filter");
  const groups = allGroups();
  if (ui.group && !groups.includes(ui.group)) ui.group = "";
  select.hidden = groups.length === 0;
  const wanted = ["", ...groups];
  const current = [...select.options].map((o) => o.value);
  if (wanted.join("\n") !== current.join("\n")) {
    select.replaceChildren(...wanted.map((g) => el("option", { value: g }, g || "All groups")));
  }
  select.value = ui.group;
}

export async function clearAllBeds() {
  const waiting = ui.state.printers.filter((p) => p.farm_state === "needs_clear");
  const names = waiting.map((p) => p.name).join(", ");
  if (!waiting.length || !confirm(`Mark these beds clear: ${names}?\nOnly do this once every bed is empty.`)) return;
  await act(() => api("/api/printers/bed-clear", { method: "POST", body: { printer_ids: waiting.map((p) => p.id) } }),
    `${waiting.length} printers ready for the next job`);
}
