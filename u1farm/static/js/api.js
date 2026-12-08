// Talking to the farm's API. The access token only ever travels in a header.

import { toast } from "./dom.js";

const TOKEN_KEY = "u1farm.token";

export class AuthError extends Error {}
/** The farm could not be reached at all (as opposed to answering with an error). */
export class NetworkError extends Error {}

export function token() { return localStorage.getItem(TOKEN_KEY) || ""; }
export function setToken(value) { localStorage.setItem(TOKEN_KEY, value); }
export function clearToken() { localStorage.removeItem(TOKEN_KEY); }

export function authHeaders() {
  return token() ? { Authorization: `Bearer ${token()}` } : {};
}

let onAuthNeeded = () => {};
let reload = async () => {};

/** Called when the API answers 401: the main module stops polling and asks for the token. */
export function setAuthHandler(fn) { onAuthNeeded = fn; }
/** How act() refreshes the page after a change. */
export function setReloader(fn) { reload = fn; }

async function errorDetail(resp) {
  try {
    const data = await resp.json();
    if (Array.isArray(data.detail)) return data.detail.map((d) => d.msg.replace(/^Value error, /, "")).join("; ");
    return data.detail || `HTTP ${resp.status}`;
  } catch {
    return resp.statusText || `HTTP ${resp.status}`;
  }
}

export async function api(path, { method = "GET", body, form } = {}) {
  const headers = authHeaders();
  let payload;
  if (form) payload = form;
  else if (body !== undefined) { headers["Content-Type"] = "application/json"; payload = JSON.stringify(body); }
  let resp;
  try {
    resp = await fetch(path, { method, headers, body: payload });
  } catch (err) {
    throw new NetworkError(`Cannot reach the farm: ${err.message}`);
  }
  if (resp.status === 401) {
    onAuthNeeded();
    throw new AuthError("Access token required");
  }
  if (!resp.ok) throw new Error(await errorDetail(resp));
  return resp.status === 204 ? null : resp.json();
}

/**
 * Run a change, report it, then refresh. A refresh failure after a change that
 * worked is not reported as the change failing.
 * @returns {Promise<boolean>} whether the change worked
 */
export async function act(fn, success, { slow = false } = {}) {
  try {
    await fn();
  } catch (err) {
    if (!(err instanceof AuthError)) toast(err.message, true);
    return false;
  }
  if (success) toast(success);
  try { await reload({ slow }); } catch { /* the next poll shows it */ }
  return true;
}
