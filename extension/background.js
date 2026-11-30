const API_BASE = "http://127.0.0.1:8000";
const MAX_TEXT_LENGTH = 2000;
const MAX_TOP_K = 10;
const RECALL_TIMEOUT_MS = 15000;
const DRAFT_TIMEOUT_MS = 30000;
const TOKEN_STORAGE_KEY = "echoxApiToken";
const ALLOWED_X_URL_PREFIXES = ["https://x.com/", "https://twitter.com/"];

function isAllowedSender(sender) {
  if (!sender || sender.id !== chrome.runtime.id) {
    return false;
  }
  const url = sender.url || sender.tab?.url || "";
  const extensionOriginPrefix = `chrome-extension://${chrome.runtime.id}/`;
  return (
    url.startsWith(extensionOriginPrefix) ||
    ALLOWED_X_URL_PREFIXES.some((prefix) => url.startsWith(prefix))
  );
}

function isTrustedExtensionPageSender(sender) {
  if (!sender || sender.id !== chrome.runtime.id) {
    return false;
  }
  const url = sender.url || "";
  return url.startsWith(`chrome-extension://${chrome.runtime.id}/`);
}

function normalizeQueryPayload(payload) {
  const rawText = typeof payload?.text === "string" ? payload.text.trim() : "";
  if (!rawText) {
    throw new Error("EMPTY_QUERY_TEXT");
  }
  const text = rawText.slice(0, MAX_TEXT_LENGTH);
  const parsedTopK = Number.parseInt(String(payload?.top_k ?? 3), 10);
  const top_k = Number.isFinite(parsedTopK) ? Math.max(1, Math.min(MAX_TOP_K, parsedTopK)) : 3;
  return { text, top_k };
}

async function getConfiguredApiToken() {
  if (!chrome?.storage?.local) return "";
  try {
    const stored = await chrome.storage.local.get(TOKEN_STORAGE_KEY);
    const token = stored?.[TOKEN_STORAGE_KEY];
    return typeof token === "string" ? token.trim() : "";
  } catch (_) {
    return "";
  }
}

async function callLocalEngine(endpoint, payload, timeoutMs = RECALL_TIMEOUT_MS) {
  const cleanPayload = normalizeQueryPayload(payload);
  const apiToken = await getConfiguredApiToken();
  const headers = { "Content-Type": "application/json" };
  if (apiToken) {
    headers["X-EchoX-Token"] = apiToken;
  }

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(`${API_BASE}${endpoint}`, {
      method: "POST",
      headers,
      body: JSON.stringify(cleanPayload),
      signal: controller.signal,
    });
    if (!res.ok) {
      throw new Error(`HTTP_${res.status}`);
    }
    return await res.json();
  } finally {
    clearTimeout(timer);
  }
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (!isAllowedSender(sender)) {
    sendResponse({ ok: false, error: "FORBIDDEN_SENDER" });
    return false;
  }
  if (!message || typeof message !== "object") {
    sendResponse({ ok: false, error: "INVALID_MESSAGE" });
    return false;
  }

  if (message.type === "ECHOX_SET_API_TOKEN") {
    if (!isTrustedExtensionPageSender(sender)) {
      sendResponse({ ok: false, error: "FORBIDDEN_EXTENSION_CONFIG" });
      return false;
    }
    const token = typeof message.token === "string" ? message.token.trim() : "";
    chrome.storage.local.set({ [TOKEN_STORAGE_KEY]: token })
      .then(() => sendResponse({ ok: true }))
      .catch((err) => sendResponse({ ok: false, error: err?.message || "STORAGE_ERROR" }));
    return true;
  }

  if (message.type === "ECHOX_RECALL") {
    callLocalEngine("/recall", message.payload, RECALL_TIMEOUT_MS)
      .then((data) => sendResponse({ ok: true, data }))
      .catch((err) => sendResponse({ ok: false, error: err?.message || "RECALL_FAILED" }));
    return true;
  }

  if (message.type === "ECHOX_DRAFT") {
    callLocalEngine("/draft", message.payload, DRAFT_TIMEOUT_MS)
      .then((data) => sendResponse({ ok: true, data }))
      .catch((err) => sendResponse({ ok: false, error: err?.message || "DRAFT_FAILED" }));
    return true;
  }

  return false;
});
