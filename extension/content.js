const MAX_TEXT_LENGTH = 2000;

const SHADOW_STYLES = `
:host {
  all: initial;
}

#echox-panel {
  position: fixed;
  bottom: 20px;
  right: 20px;
  width: 360px;
  background: rgba(22, 24, 28, 0.92);
  backdrop-filter: blur(12px);
  -webkit-backdrop-filter: blur(12px);
  border: 1px solid rgba(255, 255, 255, 0.15);
  border-radius: 16px;
  padding: 14px;
  color: #e7e9ea;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
  z-index: 99999;
  box-shadow: 0 12px 32px rgba(0, 0, 0, 0.45);
  transition: all 0.25s ease;
  box-sizing: border-box;
}

#echox-panel * {
  box-sizing: border-box;
}

#echox-panel.echox-minimized {
  width: auto;
  padding: 8px 12px;
}

#echox-panel.echox-minimized #echox-list,
#echox-panel.echox-minimized #echox-draft-box {
  display: none !important;
}

#echox-panel.echox-minimized .echox-header {
  margin-bottom: 0;
}

.echox-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  font-weight: 700;
  font-size: 13px;
  margin-bottom: 10px;
}

.echox-header-actions {
  display: flex;
  gap: 6px;
  align-items: center;
}

#echox-draft-btn,
.echox-copy-btn {
  background: #1d9bf0;
  color: #fff;
  border: none;
  border-radius: 999px;
  padding: 4px 10px;
  font-size: 11px;
  font-weight: 600;
  cursor: pointer;
  transition: background-color 0.2s ease, opacity 0.2s ease;
  line-height: 1.4;
  white-space: nowrap;
}

#echox-draft-btn:hover,
.echox-copy-btn:hover {
  background: #1a8cd8;
}

#echox-draft-btn:active,
.echox-copy-btn:active {
  opacity: 0.85;
}

#echox-minimize-btn {
  background: rgba(255, 255, 255, 0.08);
  color: #e7e9ea;
  border: 1px solid rgba(255, 255, 255, 0.15);
  border-radius: 999px;
  width: 24px;
  height: 24px;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  line-height: 1;
  padding: 0;
  transition: all 0.2s ease;
}

#echox-minimize-btn:hover {
  background: rgba(255, 255, 255, 0.16);
  border-color: rgba(255, 255, 255, 0.3);
}

#echox-list {
  font-size: 12.5px;
  line-height: 1.45;
  color: #71767b;
  max-height: 420px;
  overflow-y: auto;
  overscroll-behavior: contain;
}

.echox-card {
  background: rgba(255, 255, 255, 0.05);
  border: 1px solid rgba(255, 255, 255, 0.06);
  border-radius: 10px;
  padding: 8px 10px;
  margin-bottom: 8px;
}

.echox-meta {
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 11px;
  color: #71767b;
  margin-bottom: 4px;
}

.echox-score {
  color: #1d9bf0;
  font-weight: 500;
  margin-left: 6px;
}

.echox-link {
  color: #1d9bf0;
  text-decoration: none;
  font-weight: 500;
}

.echox-body {
  font-size: 12.5px;
  line-height: 1.45;
  color: #e7e9ea;
  word-break: break-word;
}

#echox-draft-box {
  margin-top: 10px;
  padding: 10px 12px;
  background: rgba(29, 155, 240, 0.12);
  border: 1px solid rgba(29, 155, 240, 0.3);
  border-radius: 12px;
  font-size: 12.5px;
}

.echox-draft-text {
  margin-bottom: 8px;
  line-height: 1.5;
  white-space: pre-wrap;
  word-break: break-word;
  color: #e7e9ea;
}

.echox-loading,
.echox-empty {
  font-size: 12px;
  color: #71767b;
  padding: 12px 0;
  text-align: center;
}

.echox-error {
  font-size: 12px;
  color: #f4212e;
  background: rgba(244, 33, 46, 0.1);
  border: 1px solid rgba(244, 33, 46, 0.25);
  border-radius: 8px;
  padding: 8px 10px;
  margin-top: 6px;
  line-height: 1.4;
}
`;

let lastText = "";
let debounceTimer = null;
let shadowRootRef = null;
let hostElRef = null;
let titleRef = null;
let listElRef = null;
let draftBoxRef = null;
let panelRef = null;
let activeUsername = "";

function formatPanelTitle(username) {
  return username ? `🧠 過去の @${username} の共鳴ログ` : "🧠 過去の自分の共鳴ログ";
}

function sanitizeExternalUrl(rawUrl, fallbackId = "") {
  if (typeof rawUrl === "string") {
    try {
      const parsed = new URL(rawUrl);
      if (parsed.protocol === "https:" && (parsed.hostname === "x.com" || parsed.hostname === "twitter.com")) {
        return parsed.toString();
      }
    } catch (_) {}
  }
  if (fallbackId && /^[0-9A-Za-z_-]{1,64}$/.test(String(fallbackId))) {
    if (activeUsername && /^[A-Za-z0-9_]{1,30}$/.test(activeUsername)) {
      return `https://x.com/${activeUsername}/status/${fallbackId}`;
    }
    return `https://x.com/i/web/status/${fallbackId}`;
  }
  return "#";
}

function sendBackgroundRequest(type, payload) {
  return new Promise((resolve, reject) => {
    if (typeof chrome === "undefined" || !chrome.runtime?.sendMessage) {
      reject(new Error("RUNTIME_UNAVAILABLE"));
      return;
    }
    chrome.runtime.sendMessage({ type, payload }, (response) => {
      if (chrome.runtime.lastError) {
        reject(new Error(chrome.runtime.lastError.message || "RUNTIME_ERROR"));
        return;
      }
      if (!response || !response.ok) {
        reject(new Error(response?.error || "REQUEST_FAILED"));
        return;
      }
      resolve(response.data);
    });
  });
}

function setStatusMessage(container, className, text) {
  container.replaceChildren();
  const el = document.createElement("div");
  el.className = className;
  el.textContent = text;
  container.appendChild(el);
}

function isElementVisible(el) {
  if (!el || typeof el.getBoundingClientRect !== "function") return false;
  const rect = el.getBoundingClientRect();
  if (rect.width <= 0 || rect.height <= 0) return false;
  if (typeof getComputedStyle === "function") {
    const style = getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden" || Number.parseFloat(style.opacity) === 0) {
      return false;
    }
  }
  return true;
}

function initPanel() {
  if (shadowRootRef && hostElRef && hostElRef.isConnected) return;
  if (!document.body) return;

  const existingHost = document.getElementById("echox-shadow-host");
  if (existingHost) {
    existingHost.remove();
  }

  // Isolate UI in a closed Shadow DOM so page scripts cannot read results or invoke button clicks.
  const host = document.createElement("div");
  host.id = "echox-shadow-host";
  const shadow = host.attachShadow({ mode: "closed" });

  const styleEl = document.createElement("style");
  styleEl.textContent = SHADOW_STYLES;

  const panel = document.createElement("div");
  panel.id = "echox-panel";

  const header = document.createElement("div");
  header.className = "echox-header";

  const title = document.createElement("span");
  title.textContent = formatPanelTitle(activeUsername);
  titleRef = title;

  const actions = document.createElement("div");
  actions.className = "echox-header-actions";

  const draftBtn = document.createElement("button");
  draftBtn.id = "echox-draft-btn";
  draftBtn.type = "button";
  draftBtn.textContent = "✨ 自分の文脈でドラフト生成";

  const minimizeBtn = document.createElement("button");
  minimizeBtn.id = "echox-minimize-btn";
  minimizeBtn.type = "button";
  minimizeBtn.textContent = "−";

  actions.append(draftBtn, minimizeBtn);
  header.append(title, actions);

  const draftBox = document.createElement("div");
  draftBox.id = "echox-draft-box";
  draftBox.style.display = "none";

  const listEl = document.createElement("div");
  listEl.id = "echox-list";
  listEl.textContent = "ツイートを選択・ホバーすると過去の思考が浮かびます";

  panel.append(header, draftBox, listEl);
  shadow.append(styleEl, panel);
  document.body.appendChild(host);

  shadowRootRef = shadow;
  hostElRef = host;
  panelRef = panel;
  listElRef = listEl;
  draftBoxRef = draftBox;

  minimizeBtn.addEventListener("click", (e) => {
    if (!e.isTrusted) return;
    panel.classList.toggle("echox-minimized");
    minimizeBtn.textContent = panel.classList.contains("echox-minimized") ? "＋" : "−";
  });

  draftBtn.addEventListener("click", (e) => {
    if (!e.isTrusted) return;
    if (typeof navigator !== "undefined" && navigator.userActivation && !navigator.userActivation.isActive) {
      return;
    }
    generateDraft();
  });
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initPanel);
} else {
  initPanel();
}

document.addEventListener("mouseover", (e) => {
  if (!e.isTrusted) return;
  const target = e.target;
  if (!target || typeof target.closest !== "function") return;
  const article = target.closest("article[data-testid='tweet']");
  if (!article || !isElementVisible(article)) return;

  const textEl = article.querySelector("[data-testid='tweetText']");
  if (!textEl || !isElementVisible(textEl)) return;

  const currentText = textEl.innerText.trim().slice(0, MAX_TEXT_LENGTH);
  if (currentText.length < 10 || currentText === lastText) return;

  if (debounceTimer) {
    clearTimeout(debounceTimer);
  }

  debounceTimer = setTimeout(() => {
    lastText = currentText;
    fetchMemories(currentText);
  }, 350);
});

async function fetchMemories(text) {
  initPanel();
  if (!listElRef || !draftBoxRef) return;

  draftBoxRef.style.display = "none";
  setStatusMessage(listElRef, "echox-loading", "思考空間を検索中...");

  try {
    const data = await sendBackgroundRequest("ECHOX_RECALL", {
      text: String(text).slice(0, MAX_TEXT_LENGTH),
      top_k: 3,
    });
    if (data && typeof data.username === "string") {
      const cleanUser = data.username.trim().replace(/^@+/, "");
      if (cleanUser !== activeUsername) {
        activeUsername = cleanUser;
        if (titleRef) {
          titleRef.textContent = formatPanelTitle(activeUsername);
        }
      }
    }
    const matches = Array.isArray(data) ? data : (data.matches || data.results || []);

    if (!matches || matches.length === 0) {
      setStatusMessage(listElRef, "echox-empty", "共鳴する過去の記憶は見つかりませんでした");
      return;
    }

    listElRef.replaceChildren();
    for (const m of matches) {
      const card = document.createElement("div");
      card.className = "echox-card";

      const meta = document.createElement("div");
      meta.className = "echox-meta";

      const leftGroup = document.createElement("span");
      const dateSpan = document.createElement("span");
      dateSpan.className = "echox-date";
      dateSpan.textContent = String(m.date || m.created_at || m.timestamp || "");

      let scoreStr = "";
      if (m.score !== undefined && m.score !== null) {
        scoreStr = typeof m.score === "number" ? m.score.toFixed(2) : String(m.score);
      } else if (m.similarity !== undefined && m.similarity !== null) {
        scoreStr = typeof m.similarity === "number" ? m.similarity.toFixed(2) : String(m.similarity);
      }
      const scoreSpan = document.createElement("span");
      scoreSpan.className = "echox-score";
      scoreSpan.textContent = scoreStr;
      leftGroup.append(dateSpan, scoreSpan);

      const link = document.createElement("a");
      link.className = "echox-link";
      link.href = sanitizeExternalUrl(m.url || m.link, m.id);
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = "開く ↗";

      meta.append(leftGroup, link);

      const body = document.createElement("div");
      body.className = "echox-body";
      body.textContent = String(m.text || "");

      card.append(meta, body);
      listElRef.appendChild(card);
    }
  } catch (err) {
    console.error("Failed to fetch memories:", err);
    if (listElRef) {
      setStatusMessage(listElRef, "echox-error", "ローカルサーバー(127.0.0.1:8000)が起動していません");
    }
  }
}

async function generateDraft() {
  if (!lastText) return;

  initPanel();
  if (!draftBoxRef) return;

  draftBoxRef.style.display = "block";
  setStatusMessage(draftBoxRef, "echox-loading", "✍️ 過去の文脈からドラフトを合成中...");

  try {
    const data = await sendBackgroundRequest("ECHOX_DRAFT", {
      text: lastText.slice(0, MAX_TEXT_LENGTH),
      top_k: 3,
    });
    const draftText = data && typeof data.draft === "string" ? data.draft : "";

    draftBoxRef.replaceChildren();
    const draftTextEl = document.createElement("div");
    draftTextEl.className = "echox-draft-text";
    draftTextEl.textContent = draftText;

    const copyBtn = document.createElement("button");
    copyBtn.className = "echox-copy-btn";
    copyBtn.type = "button";
    copyBtn.textContent = "📋 コピーして使う";

    draftBoxRef.append(draftTextEl, copyBtn);

    copyBtn.addEventListener("click", (e) => {
      if (!e.isTrusted) return;
      if (typeof navigator !== "undefined" && navigator.userActivation && !navigator.userActivation.isActive) {
        return;
      }
      navigator.clipboard.writeText(draftText).then(() => {
        copyBtn.textContent = "✅ コピーしました";
        setTimeout(() => {
          copyBtn.textContent = "📋 コピーして使う";
        }, 1500);
      }).catch((err) => {
        console.error("Clipboard copy failed:", err);
      });
    });
  } catch (err) {
    console.error("Failed to generate draft:", err);
    if (draftBoxRef) {
      setStatusMessage(draftBoxRef, "echox-error", "ローカルサーバー(127.0.0.1:8000)が起動していません");
    }
  }
}
