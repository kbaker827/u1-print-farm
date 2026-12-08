// Add/edit printer, find printers, and add-to-queue dialogs.

import { act, api } from "./api.js";
import { $, busy, el, grams, swatch, toast } from "./dom.js";
import { parseTarget, targetOptions } from "./queue.js";
import { ui } from "./state.js";

const TOOLHEADS = [0, 1, 2, 3];

/** Close a dialog and put focus somewhere sensible if its opener is gone. */
function closeDialog(id, fallback) {
  $(id).close();
  if (document.activeElement === document.body) fallback?.()?.focus();
}

// Printer dialog -------------------------------------------------------------

async function renderSpoolFields(p) {
  const box = $("spool-fields");
  box.replaceChildren();
  const spoolmanUrl = ui.state.settings.spoolman_url;
  $("spool-row").hidden = !p || !spoolmanUrl;
  if (!p || !spoolmanUrl) return;
  let spools = null;
  try {
    spools = await api("/api/spoolman/spools");
  } catch (err) {
    box.append(el("p", { class: "form-error" }, `${err.message}. Enter spool numbers instead.`));
  }
  for (const i of TOOLHEADS) {
    const current = p.spools?.[i] ?? "";
    const field = spools
      ? el("select", { name: `spool${i}`, "aria-label": `Spool on T${i}` },
        el("option", { value: "" }, "—"),
        spools.map((s) => el("option", { value: s.id, selected: s.id === current },
          `#${s.id} ${s.name || ""} ${s.material || ""} · ${grams(s.remaining_weight)} left`)))
      : el("input", { name: `spool${i}`, type: "number", min: 1, value: current, "aria-label": `Spool on T${i}` });
    box.append(el("label", {}, `T${i}`, field));
  }
}

export function openPrinterDialog(p = null, preset = null) {
  ui.editingPrinter = p;
  const form = $("printer-form");
  form.reset();
  $("printer-dialog-title").textContent = p ? `Edit ${p.name}` : "Add printer";
  $("delete-printer").hidden = !p;
  $("enabled-row").hidden = !p;
  $("find-printers").hidden = Boolean(p);
  $("printer-error").textContent = "";
  form.api_key.placeholder = p?.has_api_key ? "saved – leave blank to keep" : "only if set on the printer";
  $("clear-key-row").hidden = !p?.has_api_key;
  $("maintenance-row").hidden = !p;
  if (p) {
    form.maintenance_hours.value = p.maintenance.interval_hours || "";
    $("maintenance-now").textContent = `(${p.maintenance.hours} h since the last service)`;
  }
  const source = p || preset;
  if (source) {
    form.name.value = source.name || ""; form.host.value = source.host; form.port.value = source.port;
  }
  form.tags.value = p ? p.tags.join(", ") : "";
  if (p) form.enabled.checked = p.enabled;
  renderSpoolFields(p);
  $("printer-dialog").showModal();
}

function spoolsFromForm(form) {
  if ($("spool-row").hidden) return undefined;
  const spools = {};
  for (const i of TOOLHEADS) {
    const field = form[`spool${i}`];
    if (field) spools[i] = field.value ? Number(field.value) : null;
  }
  return spools;
}

export async function savePrinter(e) {
  if (e.submitter?.value !== "save") return;
  e.preventDefault();
  const form = $("printer-form");
  const body = {
    name: form.name.value, host: form.host.value, port: Number(form.port.value) || 80,
    tags: form.tags.value.split(",").map((t) => t.trim()).filter(Boolean),
  };
  const editing = ui.editingPrinter;
  if (form.api_key.value) body.api_key = form.api_key.value;
  else if (editing && form.clear_api_key.checked) body.api_key = "";
  await busy(e.submitter, async () => {
    try {
      if (editing) {
        body.enabled = form.enabled.checked;
        body.maintenance_hours = Number(form.maintenance_hours.value) || 0;
        const spools = spoolsFromForm(form);
        if (spools) body.spools = spools;
        await api(`/api/printers/${editing.id}`, { method: "PATCH", body });
      } else {
        await api("/api/printers", { method: "POST", body });
      }
    } catch (err) {
      $("printer-error").textContent = err.message;
      return;
    }
    closeDialog("printer-dialog", () => (editing && document.querySelector(`[data-edit="${editing.id}"]`)) || $("open-add-printer"));
    await act(async () => {}, editing ? "Printer saved" : "Printer added");
  });
}

export async function deletePrinter(e) {
  const p = ui.editingPrinter;
  if (!p || !confirm(`Remove ${p.name} from the farm?`)) return;
  await busy(e.currentTarget, async () => {
    try {
      await api(`/api/printers/${p.id}`, { method: "DELETE" });
    } catch (err) {
      $("printer-error").textContent = err.message;
      return;
    }
    closeDialog("printer-dialog", () => $("open-add-printer"));
    await act(async () => {}, "Printer removed");
  });
}

// Find printers ---------------------------------------------------------------

export function openDiscoverDialog() {
  $("discover-error").textContent = "";
  $("discover-results").replaceChildren();
  $("discover-dialog").showModal();
}

export async function runDiscovery(e) {
  if (e.submitter?.value !== "scan") return;
  e.preventDefault();
  const network = $("discover-form").network.value.trim();
  const results = $("discover-results");
  $("discover-error").textContent = "";
  results.replaceChildren(el("li", { class: "muted" }, "Scanning… this takes a few seconds."));
  await busy(e.submitter, async () => {
    try {
      const reply = await api("/api/discover", { method: "POST", body: network ? { network } : {} });
      $("discover-form").network.placeholder = reply.networks.join(", ");
      results.replaceChildren(...(reply.found.length ? reply.found.map((f) => el("li", {},
        el("div", { class: "item-main" },
          el("div", { class: "item-name" }, `${f.host}${f.port !== 80 ? `:${f.port}` : ""}`),
          el("div", { class: "item-meta" }, f.is_u1 ? "Snapmaker U1" : "Klipper printer (not a U1?)", ` · ${f.klippy_state || "unknown"}`)),
        el("button", { class: "btn small", type: "button", "aria-label": `Add ${f.host}`, onclick: () => {
          $("discover-dialog").close();
          openPrinterDialog(null, { name: `U1 ${f.host.split(".").pop()}`, host: f.host, port: f.port });
        } }, "Add")))
        : [el("li", { class: "muted" }, `No new printers found on ${reply.networks.join(", ")}.`)]));
    } catch (err) {
      results.replaceChildren();
      $("discover-error").textContent = err.message;
    }
  });
}

// Queue dialog -----------------------------------------------------------------

/** Queue one or more files with the same settings. */
export function openQueueDialog(files) {
  ui.queueFiles = files;
  const form = $("queue-form");
  form.reset();
  $("queue-error").textContent = "";
  $("queue-file-name").textContent = files.length === 1 ? files[0].name : `${files.length} files: ${files.map((f) => f.name).join(", ")}`;
  form.target.replaceChildren(...targetOptions("", "Any printer that fits"));
  const tools = files.flatMap((f) => f.meta.tools || []);
  $("queue-tools").replaceChildren(...tools.map((t) => el("span", { class: "chip" }, swatch(t.color), `T${t.index} ${t.material || "?"}`)));
  $("queue-dialog").showModal();
}

export async function saveQueue(e) {
  if (e.submitter?.value !== "save") return;
  e.preventDefault();
  const form = $("queue-form");
  const copies = Number(form.copies.value);
  if (!Number.isInteger(copies) || copies < 1 || copies > 100) {
    $("queue-error").textContent = "Copies must be a whole number from 1 to 100.";
    return;
  }
  const body = { copies, priority: Number(form.priority.value), ...parseTarget(form.target.value) };
  await busy(e.submitter, async () => {
    try {
      for (const file of ui.queueFiles) {
        await api("/api/jobs", { method: "POST", body: { ...body, file_id: file.id } });
      }
    } catch (err) {
      $("queue-error").textContent = err.message;
      return;
    }
    closeDialog("queue-dialog", () => $("file-input"));
    await act(async () => {}, ui.queueFiles.length > 1 ? `${ui.queueFiles.length} files queued` : "Queued");
  });
}

export async function uploadFiles(files) {
  const progress = $("upload-progress");
  const uploaded = [];
  try {
    for (const [i, file] of files.entries()) {
      progress.hidden = false;
      progress.textContent = files.length > 1 ? `Uploading ${i + 1} of ${files.length}: ${file.name}…` : `Uploading ${file.name}…`;
      const form = new FormData();
      form.append("file", file);
      try {
        uploaded.push(await api("/api/files", { method: "POST", form }));
      } catch (err) {
        toast(`${file.name}: ${err.message}`, true);
      }
    }
  } finally {
    progress.hidden = true;
  }
  if (!uploaded.length) return;
  toast(uploaded.length > 1 ? `${uploaded.length} files uploaded` : `${uploaded[0].name} uploaded`);
  await act(async () => {}, null, { slow: true });
  openQueueDialog(uploaded);
}
