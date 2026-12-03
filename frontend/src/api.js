// frontend/src/api.js
const defaultBase =
  typeof window !== "undefined" && window.location?.origin
    ? window.location.origin
    : "http://localhost:8000";

const runtimeBackendBase =
  typeof window !== "undefined" && window.__BACKEND_URL__
    ? window.__BACKEND_URL__
    : null;

export const API_BASE = runtimeBackendBase || defaultBase;

async function readErrorMessage(res, fallback = "Request failed") {
  try {
    const contentType = res.headers.get("content-type") || "";
    if (contentType.includes("application/json")) {
      const data = await res.json();
      return data?.detail || data?.message || fallback;
    }
    const text = await res.text();
    return text || fallback;
  } catch {
    return fallback;
  }
}

export async function requestApi(token, path, method = "GET", data) {
  const res = await fetch(API_BASE + "/api" + path, {
    method, headers: {"Content-Type":"application/json", ...authHeaders(token)},
    body: data === undefined ? undefined : JSON.stringify(data), cache:"no-store"
  });
  if (!res.ok) throw new Error(await readErrorMessage(res));
  return res.json();
}

const ENDPOINTS = {
  ASK_STREAM: `${API_BASE}/api/ask/stream`,

  AUTH_CONFIG: `${API_BASE}/api/auth/config`,
  AUTH_REGISTER: `${API_BASE}/api/auth/register`,
  AUTH_LOGIN: `${API_BASE}/api/auth/login`,
  AUTH_GOOGLE: `${API_BASE}/api/auth/google`,
  AUTH_ME: `${API_BASE}/api/auth/me`,

  PDF: (docId) => `${API_BASE}/api/pdf/${encodeURIComponent(docId)}`,
};

function authHeaders(token) {
  return token ? { Authorization: `Bearer ${token}` } : {};
}

export async function getAuthConfig() {
  const res = await fetch(ENDPOINTS.AUTH_CONFIG);
  if (!res.ok) throw new Error("Failed to load auth config");
  return res.json();
}

export async function registerUser({ name, email, password, captchaToken }) {
  const res = await fetch(ENDPOINTS.AUTH_REGISTER, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, email, password, captcha_token: captchaToken }),
  });
  if (!res.ok) throw new Error((await res.json().catch(() => null))?.detail || "Registration failed");
  return res.json();
}

export async function loginUser({ email, password, captchaToken }) {
  const res = await fetch(ENDPOINTS.AUTH_LOGIN, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, password, captcha_token: captchaToken }),
  });
  if (!res.ok) throw new Error((await res.json().catch(() => null))?.detail || "Login failed");
  return res.json();
}

export async function loginWithGoogle(credential) {
  const res = await fetch(ENDPOINTS.AUTH_GOOGLE, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ credential }),
  });
  if (!res.ok) throw new Error((await res.json().catch(() => null))?.detail || "Google login failed");
  return res.json();
}

export async function getCurrentUser(token) {
  const res = await fetch(ENDPOINTS.AUTH_ME, { headers: authHeaders(token) });
  if (!res.ok) throw new Error("Session expired");
  return res.json();
}

/* ASK STREAM */
export async function askStream(question, mode = "basic", { signal, token, requestId, provider, model, study_style, history, document_id, document_ids, collection_id, fallback_provider, fallback_model } = {}) {
  const res = await fetch(ENDPOINTS.ASK_STREAM, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...authHeaders(token) },
    body: JSON.stringify({ question, mode, requestId, provider, model, study_style, history, document_id, document_ids, collection_id, fallback_provider, fallback_model }),
    signal,
  });
  if (!res.ok) throw new Error(await res.text());
  return res;
}

/* NEW: Fetch full text for a given doc_id */
export async function fetchSourcePdf(docId, token) {
  if (!docId) throw new Error("docId required");
  const res = await fetch(ENDPOINTS.PDF(docId), { headers: authHeaders(token) });
  if (res.status === 404) throw new Error("PDF source not found");
  if (!res.ok) throw new Error(await readErrorMessage(res, "Failed to fetch PDF source"));
  return res.blob();
}
