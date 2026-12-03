// Thumbnails and camera frames. With an access token, images are fetched with
// it in a header and shown as blob URLs, so the token never appears in a URL.

import { authHeaders, token } from "./api.js";
import { el } from "./dom.js";

const MAX_THUMBS = 200;
const thumbCache = new Map(); // file id → Promise of a blob URL (insertion order = LRU order)

async function fetchBlobUrl(url) {
  const resp = await fetch(url, { headers: authHeaders(), cache: "no-store" });
  if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
  return URL.createObjectURL(await resp.blob());
}

function revokeLater(pending) {
  pending.then((src) => URL.revokeObjectURL(src), () => {});
}

/** A thumbnail <img>; fetched once per file and kept until the file is gone. */
export function thumbImg(fileId, cls) {
  const url = `/api/files/${fileId}/thumbnail`;
  const img = el("img", { class: cls, alt: "" });
  if (!token()) { img.src = url; return img; }
  let pending = thumbCache.get(fileId);
  if (pending) {
    thumbCache.delete(fileId); // move to the most recently used end
  } else {
    pending = fetchBlobUrl(url);
    pending.catch(() => thumbCache.delete(fileId));
  }
  thumbCache.set(fileId, pending);
  while (thumbCache.size > MAX_THUMBS) {
    const [oldest, old] = thumbCache.entries().next().value;
    thumbCache.delete(oldest);
    revokeLater(old);
  }
  pending.then((src) => { if (img.isConnected || !img.src) img.src = src; }, () => {});
  return img;
}

/** Forget thumbnails of files that no longer exist. */
export function pruneThumbs(liveFileIds) {
  for (const [id, pending] of thumbCache) {
    if (!liveFileIds.has(id)) {
      thumbCache.delete(id);
      revokeLater(pending);
    }
  }
}

function setCameraSrc(img, src) {
  const old = img.src;
  img.src = src;
  if (old.startsWith("blob:") && old !== src) URL.revokeObjectURL(old);
}

/**
 * Load the next camera frame into an <img>. One request at a time per image;
 * a frame that arrives after the card is gone is thrown away.
 */
export function loadCamera(img, printerId) {
  if (img.dataset.loading) return;
  img.dataset.loading = "1";
  const firstLoad = !img.getAttribute("src");
  fetchBlobUrl(`/api/printers/${printerId}/snapshot?t=${Date.now()}`)
    .then((src) => {
      if (img.isConnected || firstLoad) setCameraSrc(img, src);
      else URL.revokeObjectURL(src);
    }, () => {
      if (firstLoad) img.dispatchEvent(new Event("error"));
    })
    .finally(() => { delete img.dataset.loading; });
}

/** Free the camera frame held by a card that is being thrown away. */
export function disposeCard(node) {
  for (const img of node.querySelectorAll("img[data-camera]")) {
    if (img.src.startsWith("blob:")) URL.revokeObjectURL(img.src);
    img.removeAttribute("src");
  }
}
