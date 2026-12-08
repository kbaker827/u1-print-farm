// Start-up, polling and event wiring.

import { alertNewEvents } from "./alerts.js";
import { AuthError, NetworkError, act, api, clearToken, setAuthHandler, setReloader, token } from "./api.js";
import { $, busy, toast } from "./dom.js";
import {
  deletePrinter, openDiscoverDialog, openPrinterDialog, openQueueDialog, runDiscovery, savePrinter,
  saveQueue, uploadFiles,
} from "./dialogs.js";
import { pruneThumbs } from "./images.js";
import {
  clearAllBeds, refreshCameras, releasePressedCard, renderFilters, renderPrinters, renderTally,
  setPrinterDialogOpener,
} from "./printers.js";
import {
  clearQueue, exportHistory, holdAll, renderEvents, renderHistory, renderLibrary, renderQueue, setQueueDialogOpener, wireQueueDrop,
} from "./queue.js";
import {
  addTarget, askForToken, forgetToken, openSettings, quitApp, saveSettings, submitToken, testNotifications,
} from "./settings.js";
import { loadStats } from "./stats.js";
import { ui } from "./state.js";

const POLL_MS = 2000;
const SLOW_POLL_MS = 10000;
const STATS_POLL_MS = 60000;
const CAMERA_MS = 5000;
const HIDDEN_POLL_MS = 15000;

let generation = 0; // bumped on every start/stop, so old loops end
let timers = [];
let stateRequest = 0;
let connectionLost = false; // shared by every loop, so a farm that is down is reported once

function reportPollError(err, lastError) {
  if (err instanceof AuthError) return;
  if (err instanceof NetworkError) {
    if (!connectionLost) toast("Lost contact with the farm. Retrying…", true);
    connectionLost = true;
  } else if (err.message !== lastError) {
    toast(err.message, true);
  }
}

/** Fetch and draw the farm state. Overlapping calls are fine: an older reply never overwrites a newer one. */
async function refresh() {
  const request = ++stateRequest;
  const state = await api("/api/state");
  if (request !== stateRequest) return;
  if (connectionLost) { connectionLost = false; toast("Back in touch with the farm"); }
  ui.state = state;
  $("auto-dispatch").checked = state.settings.auto_dispatch;
  renderTally();
  renderFilters();
  renderPrinters();
  renderQueue();
  renderEvents();
  renderQuiet(state.quiet);
  alertNewEvents(state.events);
}

function renderQuiet(quiet) {
  const note = $("quiet-note");
  note.hidden = !(quiet?.active && autoDispatchOn());
  if (!note.hidden) note.textContent = `Quiet hours until ${quiet.until}: no jobs start on their own. "Dispatch now" still starts them.`;
}

function autoDispatchOn() { return Boolean(ui.state?.settings.auto_dispatch); }

async function loadSlow() {
  const [files, history] = await Promise.all([api("/api/files"), api("/api/history?limit=50")]);
  ui.files = files;
  pruneThumbs(new Set(files.map((f) => f.id)));
  renderLibrary();
  renderHistory(history);
}

/**
 * Run fn every ms, never twice at once (a slow farm does not pile up requests).
 * While the page is hidden it runs every hiddenMs instead, or not at all when hiddenMs is 0.
 * A failure is shown once, not on every try, and its recovery is shown too.
 */
function every(ms, fn, hiddenMs = 0) {
  const mine = generation;
  let handle;
  let lastError = "";
  const loop = async () => {
    if (!document.hidden || hiddenMs) {
      try {
        await fn();
        lastError = "";
      } catch (err) {
        reportPollError(err, lastError);
        lastError = err.message;
      }
    }
    if (mine === generation) handle = setTimeout(loop, document.hidden && hiddenMs ? hiddenMs : ms);
  };
  handle = setTimeout(loop, ms);
  timers.push(() => clearTimeout(handle));
}

function stop() {
  generation += 1;
  timers.forEach((cancel) => cancel());
  timers = [];
}

async function start() {
  stop();
  let info;
  try {
    const resp = await fetch("/api/info");
    if (!resp.ok) throw new Error(`The farm answered HTTP ${resp.status}`);
    info = await resp.json();
  } catch (err) {
    toast(`Cannot reach the farm: ${err.message}`, true);
    setTimeout(start, SLOW_POLL_MS);
    return;
  }
  ui.info = info;
  $("version").textContent = `U1 Farm ${info.version}`;
  if (info.token_required && !token()) { askForToken(); return; }
  try {
    await refresh();
    await Promise.all([loadSlow(), loadStats()]);
  } catch (err) {
    if (err instanceof AuthError) return; // the token dialog is open
    toast(err.message, true);
  }
  // In a background tab only the farm state is fetched (for browser alerts), and slowly
  every(POLL_MS, refresh, HIDDEN_POLL_MS);
  every(SLOW_POLL_MS, loadSlow);
  every(STATS_POLL_MS, loadStats);
  every(CAMERA_MS, async () => refreshCameras());
}

/** Catch up at once when the dashboard comes back into view. */
function onVisible() {
  if (document.hidden || !ui.state) return;
  Promise.all([refresh(), loadSlow()]).then(refreshCameras).catch(() => { /* the polls report it */ });
}

function onAuthNeeded() {
  const hadToken = Boolean(token());
  stop();
  clearToken();
  askForToken(hadToken ? "The saved access token was not accepted. Enter the current one." : "");
}

function wireDialogs() {
  setPrinterDialogOpener(openPrinterDialog);
  setQueueDialogOpener(openQueueDialog);
  $("open-add-printer").addEventListener("click", () => openPrinterDialog());
  $("empty-add-printer").addEventListener("click", () => openPrinterDialog());
  $("empty-find-printers").addEventListener("click", openDiscoverDialog);
  $("find-printers").addEventListener("click", () => { $("printer-dialog").close(); openDiscoverDialog(); });
  $("printer-form").addEventListener("submit", savePrinter);
  $("delete-printer").addEventListener("click", deletePrinter);
  $("queue-form").addEventListener("submit", saveQueue);
  $("discover-form").addEventListener("submit", runDiscovery);
  $("open-settings").addEventListener("click", openSettings);
  $("settings-form").addEventListener("submit", saveSettings);
  $("add-target").addEventListener("click", addTarget);
  $("test-notify").addEventListener("click", testNotifications);
  $("forget-token").addEventListener("click", forgetToken);
  $("quit-app").addEventListener("click", (e) => quitApp(e, stop));
  $("token-form").addEventListener("submit", (e) => submitToken(e, start));
  // The token dialog cannot be dismissed: nothing works without the token
  $("token-dialog").addEventListener("cancel", (e) => e.preventDefault());
}

function wireUploads() {
  const drop = $("dropzone");
  $("file-input").addEventListener("change", (e) => { uploadFiles([...e.target.files]); e.target.value = ""; });
  drop.addEventListener("dragover", (e) => {
    if (e.dataTransfer.types.includes("Files")) { e.preventDefault(); drop.classList.add("over"); }
  });
  drop.addEventListener("dragleave", () => drop.classList.remove("over"));
  drop.addEventListener("drop", (e) => {
    e.preventDefault();
    drop.classList.remove("over");
    if (e.dataTransfer.files.length) uploadFiles([...e.dataTransfer.files]);
  });
}

function wireUp() {
  wireDialogs();
  wireUploads();
  wireQueueDrop();
  document.addEventListener("visibilitychange", onVisible);
  document.addEventListener("pointerup", releasePressedCard);
  document.addEventListener("pointercancel", releasePressedCard);
  $("group-filter").addEventListener("change", (e) => { ui.group = e.target.value; renderPrinters(); });
  $("clear-all").addEventListener("click", clearAllBeds);
  $("auto-dispatch").addEventListener("change", (e) =>
    act(() => api("/api/settings", { method: "PATCH", body: { auto_dispatch: e.target.checked } }),
      e.target.checked ? "Auto-dispatch on" : "Auto-dispatch off"));
  $("dispatch-now").addEventListener("click", () => act(() => api("/api/dispatch", { method: "POST" }), "Checking for ready printers"));
  $("clear-history").addEventListener("click", () =>
    confirm("Clear all finished jobs from the history?") && act(() => api("/api/history", { method: "DELETE" }), null, { slow: true }));
  $("hold-all").addEventListener("click", (e) => busy(e.currentTarget, holdAll));
  $("clear-queue").addEventListener("click", (e) => busy(e.currentTarget, clearQueue));
  $("export-history").addEventListener("click", (e) =>
    busy(e.currentTarget, () => exportHistory().catch((err) => toast(err.message, true))));
  $("stats-days").addEventListener("change", () => loadStats().catch((err) => toast(err.message, true)));
}

setAuthHandler(onAuthNeeded);
setReloader(async ({ slow }) => {
  await refresh();
  if (slow) await loadSlow();
});
wireUp();
start();
