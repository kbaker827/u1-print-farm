// Shared dashboard state.

export const STATE_LABELS = {
  printing: "Printing", paused: "Paused", ready: "Ready", needs_clear: "Clear bed",
  error: "Error", offline: "Offline", disabled: "Disabled",
};

export const ui = {
  info: null,         // the /api/info reply (version, token_required, can_quit)
  state: null,        // the last /api/state reply
  files: [],
  filter: "all",
  group: "",          // printer group shown, "" for all
  viewMode: new Map(), // printer id → "job" | "camera"
  cards: new Map(),    // printer id → { signature, node }
  pressedCard: null,   // a card under a pressed pointer is not swapped out mid-click
  editingPrinter: null,
  queueFiles: [],
  dragJob: null,
};

export function printerById(id) {
  return ui.state ? ui.state.printers.find((p) => p.id === id) : undefined;
}

export function allGroups() {
  if (!ui.state) return [];
  return [...new Set(ui.state.printers.flatMap((p) => p.tags || []))].sort((a, b) => a.localeCompare(b));
}
