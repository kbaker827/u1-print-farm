// Settings (dispatch, notifications, Spoolman, slicer upload) and the access token.

import { alertsOn, alertsSupported, setAlerts } from "./alerts.js";
import { AuthError, act, api, clearToken, setToken, token } from "./api.js";
import { $, busy, el } from "./dom.js";
import { ui } from "./state.js";

const EVENT_LABELS = {
  job_done: "A job finished (its bed needs clearing)",
  job_failed: "A job failed",
  job_cancelled: "A job was cancelled",
  dispatch_error: "A job could not be sent",
  printer_error: "A printer went into an error state",
  printer_offline: "A printer went offline",
  print_end: "Any print ended, including ones started outside the farm",
  spoolman_error: "Filament use could not be recorded in Spoolman",
  dispatched: "A job was sent to a printer and started",
  maintenance_due: "A printer is due for its service",
};
const TARGET_TYPES = [["webhook", "Webhook (JSON)"], ["ntfy", "ntfy"], ["discord", "Discord"]];

function targetRow(target = { type: "ntfy", url: "" }) {
  const row = el("div", { class: "target-row" },
    el("select", { "aria-label": "Notification service", "data-field": "type" },
      TARGET_TYPES.map(([v, label]) => el("option", { value: v, selected: target.type === v }, label))),
    el("input", { "aria-label": "Address to send to", "data-field": "url", value: target.url,
      placeholder: "https://ntfy.sh/my-farm", maxlength: 500 }),
    el("button", { class: "icon-btn", type: "button", title: "Remove", "aria-label": "Remove this notification",
      onclick: () => row.remove() }, "✕"));
  return row;
}

function readTargets() {
  return [...$("notify-targets").children]
    .map((row) => ({
      type: row.querySelector("[data-field=type]").value,
      url: row.querySelector("[data-field=url]").value.trim(),
    }))
    .filter((t) => t.url);
}

export function openSettings() {
  const form = $("settings-form");
  const s = ui.state.settings;
  form.auto_dispatch.checked = s.auto_dispatch;
  form.match_materials.checked = s.match_materials;
  form.match_colors.checked = s.match_colors;
  form.spoolman_url.value = s.spoolman_url || "";
  form.quiet_start.value = s.quiet_start || "";
  form.quiet_end.value = s.quiet_end || "";
  $("farm-clock").textContent = ui.state.quiet?.clock
    ? `The farm's clock says ${ui.state.quiet.clock}; quiet hours follow it.` : "";
  form.browser_alerts.checked = alertsOn();
  form.browser_alerts.disabled = !alertsSupported();
  $("browser-alerts-note").textContent = alertsSupported()
    ? "" : "Browsers only allow alerts on https or when the dashboard is opened on the farm computer itself.";
  $("notify-targets").replaceChildren(...s.notifications.map(targetRow));
  $("notify-events").replaceChildren(...Object.entries(EVENT_LABELS).map(([key, label]) =>
    el("label", { class: "check" },
      el("input", { type: "checkbox", name: "notify_event", value: key, checked: s.notify_events.includes(key) }),
      label)));
  $("settings-error").textContent = "";
  $("settings-ok").textContent = "";
  $("slicer-url").textContent = location.origin;
  $("slicer-key").textContent = token() ? "your access token" : "anything (no token is set)";
  $("forget-token").hidden = !token();
  $("app-row").hidden = !ui.info?.can_quit;
  $("settings-dialog").showModal();
}

export function addTarget() {
  const row = targetRow();
  $("notify-targets").append(row);
  row.querySelector("input").focus();
}

export async function testNotifications(e) {
  const targets = readTargets();
  if (!targets.length) { $("settings-error").textContent = "Add an address to send to first."; return; }
  $("settings-ok").textContent = "";
  await busy(e.currentTarget, async () => {
    try {
      const { results } = await api("/api/notifications/test", { method: "POST", body: { notifications: targets } });
      const failed = results.filter((r) => r.error);
      $("settings-error").textContent = failed.length
        ? failed.map((r) => `${r.url}: ${r.error}`).join("; ")
        : "";
      if (!failed.length) $("settings-ok").textContent = `Test sent to ${results.length} address${results.length > 1 ? "es" : ""}.`;
    } catch (err) {
      $("settings-error").textContent = err.message;
    }
  });
}

export async function saveSettings(e) {
  if (e.submitter?.value !== "save") return;
  e.preventDefault();
  const form = $("settings-form");
  const body = {
    auto_dispatch: form.auto_dispatch.checked,
    match_materials: form.match_materials.checked,
    match_colors: form.match_colors.checked,
    notifications: readTargets(),
    notify_events: [...form.querySelectorAll("input[name=notify_event]:checked")].map((i) => i.value),
    spoolman_url: form.spoolman_url.value.trim(),
    quiet_start: form.quiet_start.value,
    quiet_end: form.quiet_end.value,
  };
  if (Boolean(body.quiet_start) !== Boolean(body.quiet_end)) {
    $("settings-error").textContent = "Enter both quiet hours times, or neither.";
    return;
  }
  await busy(e.submitter, async () => {
    try {
      await api("/api/settings", { method: "PATCH", body });
    } catch (err) {
      $("settings-error").textContent = err.message;
      $("settings-error").scrollIntoView({ block: "nearest" });
      return;
    }
    // Only once the farm settings are saved, so a failed save changes nothing
    const alertProblem = await setAlerts(form.browser_alerts.checked);
    if (alertProblem) {
      $("settings-error").textContent = `Settings saved, but: ${alertProblem}`;
      form.browser_alerts.checked = false;
      return;
    }
    $("settings-dialog").close();
    await act(async () => {}, "Settings saved");
  });
}

export function forgetToken() {
  if (!confirm("Forget the access token on this browser? You will be asked for it again.")) return;
  clearToken();
  location.reload();
}

/** Stop the desktop app's server, then cover the page: nothing on it works any more. */
export async function quitApp(e, onStopped) {
  if (!confirm("Quit U1 Farm? No new jobs are sent until you open it again. Prints already running carry on.")) return;
  await busy(e.currentTarget, async () => {
    try {
      await api("/api/quit", { method: "POST" });
    } catch (err) {
      $("settings-error").textContent = err.message;
      return;
    }
    $("settings-dialog").close();
    onStopped();
    $("stopped").hidden = false;
  });
}

// Access token --------------------------------------------------------------------

export function askForToken(message = "") {
  const dialog = $("token-dialog");
  $("token-error").textContent = message;
  if (!dialog.open) dialog.showModal();
  $("token-form").token.focus();
}

/** Check a token against the API before keeping it. */
export async function submitToken(e, onAccepted) {
  e.preventDefault();
  const value = e.target.token.value.trim();
  if (!value) return;
  await busy(e.submitter, async () => {
    setToken(value);
    try {
      await api("/api/summary");
    } catch (err) {
      clearToken();
      $("token-error").textContent = err instanceof AuthError ? "That token was not accepted." : err.message;
      return;
    }
    e.target.reset();
    $("token-dialog").close();
    onAccepted();
  });
}
