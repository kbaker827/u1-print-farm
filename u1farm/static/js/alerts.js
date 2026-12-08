// Browser alerts: a system notification for farm events while the dashboard is in the background.
// Opt-in per browser. Browsers only allow them on https or on this computer (localhost).

const ALERTS_KEY = "u1farm.alerts";
const ALERT_KINDS = new Set(["job_done", "job_failed", "printer_error", "printer_offline", "dispatch_error", "maintenance_due"]);

let newestSeen = null; // the newest event time already handled; null until the first state arrives

export function alertsSupported() {
  return typeof Notification !== "undefined" && window.isSecureContext;
}

export function alertsOn() {
  return alertsSupported() && localStorage.getItem(ALERTS_KEY) === "on" && Notification.permission === "granted";
}

/** Turn alerts on or off for this browser. Returns an error message, or "" when it worked. */
export async function setAlerts(wanted) {
  if (!wanted) { localStorage.removeItem(ALERTS_KEY); return ""; }
  if (!alertsSupported()) return "This browser only allows alerts on https or on the farm computer itself.";
  const permission = Notification.permission === "default" ? await Notification.requestPermission() : Notification.permission;
  if (permission !== "granted") return "Alerts are blocked for this page in the browser's site settings.";
  localStorage.setItem(ALERTS_KEY, "on");
  return "";
}

/** Show the events that arrived since the last poll, only while the page is hidden. */
export function alertNewEvents(events) {
  const newest = events.length ? events[0].time : 0;
  if (newestSeen === null) { newestSeen = newest; return; } // never alert the backlog on load
  const fresh = events.filter((e) => e.time > newestSeen);
  newestSeen = Math.max(newestSeen, newest);
  if (!alertsOn() || !document.hidden) return;
  for (const e of fresh.reverse()) {
    if (!ALERT_KINDS.has(e.kind)) continue;
    try {
      new Notification("U1 Farm", { body: e.message, tag: `${e.kind}-${e.time}` });
    } catch { /* some browsers only allow notifications from a service worker */ }
  }
}
