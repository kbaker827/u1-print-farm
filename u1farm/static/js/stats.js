// Farm statistics: totals, a daily chart and a per-printer table.

import { api } from "./api.js";
import { $, duration, el, grams } from "./dom.js";

function percent(value) {
  return value === null || value === undefined ? "–" : `${Math.round(value * 100)}%`;
}

function tiles(totals) {
  return [
    ["Jobs finished", totals.jobs],
    ["Success rate", percent(totals.success_rate)],
    ["Printing time", duration(totals.print_seconds)],
    ["Farm utilisation", percent(totals.utilisation)],
    ["Filament used", grams(totals.filament_grams)],
  ].map(([label, value]) => el("div", { class: "tile" }, el("dt", {}, label), el("dd", {}, value)));
}

function chart(daily) {
  const most = Math.max(1, ...daily.map((d) => d.done + d.failed + d.cancelled));
  return daily.map((d) => {
    const total = d.done + d.failed + d.cancelled;
    const label = `${d.date}: ${d.done} done, ${d.failed} failed, ${d.cancelled} cancelled`;
    return el("div", { class: "bar", title: label, role: "img", "aria-label": label },
      el("i", { class: "done", style: `height:${(d.done / most) * 100}%` }),
      el("i", { class: "failed", style: `height:${((d.failed + d.cancelled) / most) * 100}%` }),
      total ? null : el("i", { class: "none" }));
  });
}

function printerRows(printers) {
  return printers.map((p) => el("tr", {},
    el("td", {}, p.name),
    el("td", { class: "num" }, p.jobs),
    el("td", { class: "num" }, percent(p.success_rate)),
    el("td", { class: "num" }, duration(p.print_seconds)),
    el("td", {}, el("div", { class: "meter", role: "meter", "aria-label": `${p.name} utilisation`,
      "aria-valuenow": Math.round((p.utilisation || 0) * 100), "aria-valuemin": 0, "aria-valuemax": 100 },
    el("i", { style: `width:${(p.utilisation || 0) * 100}%` })), el("span", { class: "num" }, percent(p.utilisation))),
    el("td", { class: "num" }, grams(p.filament_grams))));
}

export async function loadStats() {
  const days = Number($("stats-days").value) || 30;
  const stats = await api(`/api/stats?days=${days}`);
  $("stats-tiles").replaceChildren(...tiles(stats.totals));
  $("stats-chart").replaceChildren(...chart(stats.daily));
  $("stats-printers").replaceChildren(...(stats.printers.length ? printerRows(stats.printers)
    : [el("tr", {}, el("td", { colspan: 6, class: "muted" }, "Add printers to see their numbers."))]));
}
