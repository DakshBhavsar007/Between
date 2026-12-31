/**
 * Multi-backend health race & failover resolver for Between AI.
 *
 * In production, probes all 3 backend origins in parallel via GET /health:
 *   - https://api.between.indevs.in
 *   - https://apibackup.between.indevs.in
 *   - https://apibackup1.between.indevs.in
 *
 * The first origin returning HTTP 2xx wins and is used for all subsequent
 * API requests (cached in memory + sessionStorage, allowlist-validated).
 * If a subsequent request fails with a network error, the resolver resets
 * and re-races automatically.
 *
 * In local development (localhost / 127.0.0.1) or when VITE_API_URL is
 * explicitly set without VITE_BACKEND_URLS, it returns that single origin
 * without hitting production endpoints.
 */

export const PRODUCTION_BACKEND_ORIGINS = [
  "https://api.between.indevs.in",
  "https://apibackup.between.indevs.in",
  "https://apibackup1.between.indevs.in",
];

const STORAGE_KEY = "between_active_backend_origin";
const HEALTH_TIMEOUT_MS = 8000;

let _cachedOrigin = null;
let _inflightPromise = null;

function normalizeOrigin(raw) {
  if (!raw || typeof raw !== "string") return "";
  return raw.trim().replace(/\/+$/, "").replace(/\/api\/v1$/i, "");
}

function getCandidateOrigins() {
  if (typeof window === "undefined") {
    return ["http://127.0.0.1:8000"];
  }

  const multiEnv = import.meta.env?.VITE_BACKEND_URLS;
  if (multiEnv && typeof multiEnv === "string") {
    const parsed = multiEnv
      .split(",")
      .map(normalizeOrigin)
      .filter((u) => /^https?:\/\//i.test(u));
    if (parsed.length > 0) return Array.from(new Set(parsed));
  }

  const singleEnv = normalizeOrigin(import.meta.env?.VITE_API_URL || "");
  if (singleEnv) {
    return [singleEnv];
  }

  const host = window.location.hostname || "";
  if (host === "localhost" || host === "127.0.0.1") {
    return ["http://127.0.0.1:8000"];
  }

  return PRODUCTION_BACKEND_ORIGINS;
}

function readStoredOrigin(allowed) {
  if (typeof window === "undefined") return null;
  try {
    const stored = normalizeOrigin(window.sessionStorage.getItem(STORAGE_KEY) || "");
    if (stored && allowed.includes(stored)) return stored;
  } catch {
    // ignore storage access errors
  }
  return null;
}

function writeStoredOrigin(origin) {
  if (typeof window === "undefined" || !origin) return;
  try {
    window.sessionStorage.setItem(STORAGE_KEY, origin);
  } catch {
    // ignore storage access errors
  }
}

function clearStoredOrigin() {
  if (typeof window === "undefined") return;
  try {
    window.sessionStorage.removeItem(STORAGE_KEY);
  } catch {
    // ignore
  }
}

async function probeOrigin(origin, timeoutMs = HEALTH_TIMEOUT_MS) {
  const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
  const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : null;
  try {
    const res = await fetch(`${origin}/health`, {
      method: "GET",
      cache: "no-store",
      ...(controller ? { signal: controller.signal } : {}),
    });
    if (!res.ok) {
      throw new Error(`Health check HTTP ${res.status}`);
    }
    return origin;
  } finally {
    if (timer) clearTimeout(timer);
  }
}

export function getActiveBackendOrigin() {
  const allowed = getCandidateOrigins();
  if (allowed.length === 1) return allowed[0];
  if (_cachedOrigin && allowed.includes(_cachedOrigin)) return _cachedOrigin;
  const stored = readStoredOrigin(allowed);
  if (stored) {
    _cachedOrigin = stored;
    return stored;
  }
  return allowed[0];
}

export function getActiveApiBase() {
  return `${getActiveBackendOrigin()}/api/v1`;
}

export function resetBackendOrigin() {
  _cachedOrigin = null;
  _inflightPromise = null;
  clearStoredOrigin();
}

export function resolveBackendOrigin({ force = false, timeoutMs = HEALTH_TIMEOUT_MS } = {}) {
  const allowed = getCandidateOrigins();
  if (allowed.length === 1) {
    _cachedOrigin = allowed[0];
    return Promise.resolve(allowed[0]);
  }
  if (!force) {
    if (_cachedOrigin && allowed.includes(_cachedOrigin)) {
      return Promise.resolve(_cachedOrigin);
    }
    const stored = readStoredOrigin(allowed);
    if (stored) {
      _cachedOrigin = stored;
      return Promise.resolve(stored);
    }
  } else {
    _cachedOrigin = null;
    clearStoredOrigin();
  }

  if (_inflightPromise) return _inflightPromise;

  _inflightPromise = Promise.any(allowed.map((origin) => probeOrigin(origin, timeoutMs)))
    .then((winner) => {
      _cachedOrigin = winner;
      writeStoredOrigin(winner);
      return winner;
    })
    .catch(() => {
      // Fallback to primary origin if all probes fail (e.g. cold start / transient offline)
      return allowed[0];
    })
    .finally(() => {
      _inflightPromise = null;
    });

  return _inflightPromise;
}

/**
 * Fetch wrapper that races /health across configured backend origins on first
 * production request (when multiple candidates exist) and retries once after
 * re-probing on a pure network error.
 */
export async function fetchWithBackendFailover(pathWithLeadingSlash, opts = {}) {
  const allowed = getCandidateOrigins();
  const origin = allowed.length > 1 ? await resolveBackendOrigin() : allowed[0];
  try {
    return await fetch(`${origin}${pathWithLeadingSlash}`, opts);
  } catch (err) {
    const isAbort = err?.name === "AbortError";
    if (allowed.length > 1 && !isAbort) {
      resetBackendOrigin();
      const nextOrigin = await resolveBackendOrigin({ force: true });
      if (nextOrigin && nextOrigin !== origin) {
        return fetch(`${nextOrigin}${pathWithLeadingSlash}`, opts);
      }
    }
    throw err;
  }
}

// Kick off the parallel /health race immediately on browser load in multi-backend mode.
if (typeof window !== "undefined" && getCandidateOrigins().length > 1) {
  resolveBackendOrigin();
}
