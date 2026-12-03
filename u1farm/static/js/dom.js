// DOM building and formatting helpers. All dynamic text goes in as text nodes.

export const $ = (id) => document.getElementById(id);

/**
 * Build an element. Children are nodes or strings (always inserted as text).
 * @param {string} tag
 * @param {Record<string, unknown>} attrs  on* keys become event listeners
 * @returns {HTMLElement}
 */
export function el(tag, attrs = {}, ...children) {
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

/** Show a short message; repeated messages are announced again. */
export function toast(message, isError = false) {
  const t = $("toast");
  t.textContent = "";
  t.classList.toggle("err", isError);
  requestAnimationFrame(() => {
    t.textContent = message;
    t.classList.add("show");
  });
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => t.classList.remove("show"), isError ? 6000 : 3500);
}

/** Disable a button while an async action runs, so it cannot be sent twice. */
export async function busy(button, fn) {
  if (!button) return fn();
  if (button.disabled) return undefined;
  button.disabled = true;
  try {
    return await fn();
  } finally {
    button.disabled = false;
  }
}

// Formatting ------------------------------------------------------------------

export function duration(seconds) {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return "–";
  const s = Math.max(0, Math.round(seconds));
  const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), m = Math.floor((s % 3600) / 60);
  if (d) return `${d}d ${h}h`;
  if (h) return `${h}h ${String(m).padStart(2, "0")}m`;
  return s < 60 ? "<1m" : `${m}m`;
}

export function temp(h) {
  if (!h || h.temperature === null || h.temperature === undefined) return "–";
  const t = Math.round(h.temperature);
  return h.target ? `${t}/${Math.round(h.target)}°` : `${t}°`;
}

export function clock(ts) {
  return new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

export function dateTime(ts) {
  return ts ? new Date(ts * 1000).toLocaleString([], { dateStyle: "short", timeStyle: "short" }) : "–";
}

export function bytes(n) {
  if (n >= 999.5e3) return `${(n / 1e6).toFixed(1)} MB`;
  return `${Math.max(n ? 1 : 0, Math.round(n / 1e3))} kB`;
}

export function grams(g) {
  if (!g) return "0 g";
  return g >= 1000 ? `${(g / 1000).toFixed(2)} kg` : `${Math.round(g)} g`;
}

const SAFE_COLOR = /^#[0-9A-Fa-f]{6}$/;

export function swatch(color) {
  return el("i", { class: "swatch", style: SAFE_COLOR.test(color || "") ? `background:${color}` : null });
}

export function toolChips(tools) {
  return (tools || []).map((t) =>
    el("span", { class: "chip", title: `T${t.index}${t.grams ? ` · ${t.grams} g` : ""}` },
      swatch(t.color), `T${t.index} ${t.material || "?"}`));
}
