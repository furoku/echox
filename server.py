import sys

sys.dont_write_bytecode = True

"""
EchoX Local Recall & Contextual Draft Engine
Provides ultra-fast cosine similarity search over personal tweet memory embeddings
and generates contextual reply drafts.
"""

from collections import defaultdict, deque
import hmac
import json
import os
import re
import threading
import time
from typing import Any

import numpy as np
import requests
from fastapi import FastAPI
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field, field_validator

# Module-level constants
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

OLLAMA_EMBED_URL = os.environ.get("OLLAMA_EMBED_URL", "http://localhost:11434/api/embed")
OLLAMA_GEN_URL = os.environ.get("OLLAMA_GEN_URL", "http://localhost:11434/api/generate")
EMBED_MODEL = os.environ.get("OLLAMA_EMBED_MODEL", "embeddinggemma-2")
LLM_MODEL = os.environ.get("OLLAMA_LLM_MODEL", "gemma3:12b")
MATRYOSHKA_DIM = 256

MAX_QUERY_TEXT_CHARS = 2000
MAX_TOP_K = 10
MAX_REQUEST_BODY_BYTES = 16384
MAX_PROMPT_SNIPPET_CHARS = 300
OLLAMA_NUM_PREDICT = 200
RECALL_RATE_LIMIT_PER_MIN = 60
DRAFT_RATE_LIMIT_PER_MIN = 15
OLLAMA_STATUS_CACHE_TTL_SEC = 5.0

ALLOWED_LOCAL_HOSTNAMES = {"localhost", "127.0.0.1", "[::1]"}
CHROME_EXTENSION_ORIGIN_RE = re.compile(r"^chrome-extension://[a-p]{32}$")
VALID_USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{1,30}$")

_ollama_status_lock = threading.Lock()
_ollama_status_cache: dict[str, Any] = {"value": None, "expires_at": 0.0}

_rate_limit_lock = threading.Lock()
_rate_limit_buckets: dict[str, deque[float]] = defaultdict(deque)

_recall_semaphore = threading.BoundedSemaphore(4)
_draft_semaphore = threading.BoundedSemaphore(2)


def get_data_dir() -> str:
    return os.environ.get("ECHOX_DATA_DIR", "").strip() or os.path.join(BASE_DIR, "data")


def reset_security_state() -> None:
    """Reset in-memory security caches and rate limiters (primarily for tests)."""
    with _rate_limit_lock:
        _rate_limit_buckets.clear()
    with _ollama_status_lock:
        _ollama_status_cache["value"] = None
        _ollama_status_cache["expires_at"] = 0.0


def _extract_hostname(host_header: str) -> str:
    host = (host_header or "").strip().lower()
    if not host:
        return ""
    if host.startswith("["):
        end_bracket = host.find("]")
        if end_bracket != -1:
            return host[: end_bracket + 1]
        return host
    return host.split(":", 1)[0]


def is_allowed_host(host_header: str) -> bool:
    if not host_header:
        return True
    return _extract_hostname(host_header) in ALLOWED_LOCAL_HOSTNAMES


def _is_truthy_env(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes"}


def is_allowed_origin(origin: str) -> bool:
    allowed_id = os.environ.get("ECHOX_ALLOWED_EXTENSION_ID", "").strip()
    if allowed_id:
        return hmac.compare_digest(origin, f"chrome-extension://{allowed_id}")
    if _is_truthy_env("ECHOX_ALLOW_ANY_EXTENSION_ORIGIN"):
        return bool(CHROME_EXTENSION_ORIGIN_RE.fullmatch(origin))
    return False


def _check_rate_limit(bucket_key: str, limit_per_min: int) -> tuple[bool, int]:
    now = time.monotonic()
    cutoff = now - 60.0
    with _rate_limit_lock:
        if len(_rate_limit_buckets) >= 2048 and bucket_key not in _rate_limit_buckets:
            _rate_limit_buckets.clear()
        q = _rate_limit_buckets[bucket_key]
        while q and q[0] <= cutoff:
            q.popleft()
        if len(q) >= limit_per_min:
            retry_after = max(1, int(60.0 - (now - q[0])) + 1)
            return False, retry_after
        q.append(now)
        return True, 0


class EchoXSecurityMiddleware:
    """Pure ASGI middleware enforcing Host/Origin isolation, body limits, rate limits, and concurrency bounds."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = {
            k.decode("latin-1").lower(): v.decode("latin-1")
            for k, v in scope.get("headers", [])
        }
        host_header = headers.get("host", "")
        if host_header and not is_allowed_host(host_header):
            resp = JSONResponse({"detail": "Host not allowed"}, status_code=403)
            await resp(scope, receive, send)
            return

        origin = headers.get("origin")
        origin_allowed = False
        if origin is not None:
            if not is_allowed_origin(origin):
                resp = JSONResponse({"detail": "Origin not allowed"}, status_code=403)
                await resp(scope, receive, send)
                return
            origin_allowed = True

        method = scope.get("method", "GET").upper()
        if method == "OPTIONS":
            cors_headers = {}
            if origin_allowed and origin:
                cors_headers = {
                    "Access-Control-Allow-Origin": origin,
                    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                    "Access-Control-Allow-Headers": "Content-Type, X-EchoX-Token",
                    "Vary": "Origin",
                }
            resp = Response(status_code=204, headers=cors_headers)
            await resp(scope, receive, send)
            return

        path = scope.get("path", "")
        if path in {"/recall", "/draft"}:
            expected_token = os.environ.get("ECHOX_API_TOKEN", "").strip()
            if expected_token:
                provided_token = headers.get("x-echox-token", "")
                if not provided_token or not hmac.compare_digest(provided_token, expected_token):
                    resp = JSONResponse({"detail": "Unauthorized"}, status_code=401)
                    await resp(scope, receive, send)
                    return
            elif not _is_truthy_env("ECHOX_ALLOW_UNAUTHENTICATED_LOCAL"):
                resp = JSONResponse(
                    {
                        "detail": "ECHOX_API_TOKEN is required (set ECHOX_ALLOW_UNAUTHENTICATED_LOCAL=1 only for local development)"
                    },
                    status_code=401,
                )
                await resp(scope, receive, send)
                return

        content_len_raw = headers.get("content-length")
        if content_len_raw is not None:
            try:
                content_len = int(content_len_raw)
            except ValueError:
                resp = JSONResponse({"detail": "Invalid Content-Length"}, status_code=400)
                await resp(scope, receive, send)
                return
            if content_len > MAX_REQUEST_BODY_BYTES:
                resp = JSONResponse({"detail": "Request body too large"}, status_code=413)
                await resp(scope, receive, send)
                return

        client_tuple = scope.get("client")
        client_host = client_tuple[0] if client_tuple else "local"
        sem = None
        if path == "/recall" and method == "POST":
            ok, retry_after = _check_rate_limit(f"recall:{client_host}", RECALL_RATE_LIMIT_PER_MIN)
            if not ok:
                resp = JSONResponse(
                    {"detail": "Rate limit exceeded"},
                    status_code=429,
                    headers={"Retry-After": str(retry_after)},
                )
                await resp(scope, receive, send)
                return
            if not _recall_semaphore.acquire(blocking=False):
                resp = JSONResponse(
                    {"detail": "Too many concurrent recall requests"},
                    status_code=429,
                    headers={"Retry-After": "2"},
                )
                await resp(scope, receive, send)
                return
            sem = _recall_semaphore
        elif path == "/draft" and method == "POST":
            ok, retry_after = _check_rate_limit(f"draft:{client_host}", DRAFT_RATE_LIMIT_PER_MIN)
            if not ok:
                resp = JSONResponse(
                    {"detail": "Rate limit exceeded"},
                    status_code=429,
                    headers={"Retry-After": str(retry_after)},
                )
                await resp(scope, receive, send)
                return
            if not _draft_semaphore.acquire(blocking=False):
                resp = JSONResponse(
                    {"detail": "Too many concurrent draft requests"},
                    status_code=429,
                    headers={"Retry-After": "2"},
                )
                await resp(scope, receive, send)
                return
            sem = _draft_semaphore

        try:
            if method in {"POST", "PUT", "PATCH"}:
                chunks: list[bytes] = []
                total_bytes = 0
                while True:
                    message = await receive()
                    msg_type = message.get("type")
                    if msg_type == "http.request":
                        body_chunk = message.get("body", b"")
                        total_bytes += len(body_chunk)
                        if total_bytes > MAX_REQUEST_BODY_BYTES:
                            resp = JSONResponse({"detail": "Request body too large"}, status_code=413)
                            await resp(scope, receive, send)
                            return
                        chunks.append(body_chunk)
                        if not message.get("more_body", False):
                            break
                    elif msg_type == "http.disconnect":
                        return
                    else:
                        break
                full_body = b"".join(chunks)
                sent_body = False

                async def app_receive():
                    nonlocal sent_body
                    if not sent_body:
                        sent_body = True
                        return {"type": "http.request", "body": full_body, "more_body": False}
                    return await receive()
            else:
                app_receive = receive

            async def send_with_origin(message):
                if message["type"] == "http.response.start":
                    if origin_allowed and origin:
                        raw_headers = list(message.get("headers", []))
                        raw_headers.append((b"access-control-allow-origin", origin.encode("latin-1")))
                        raw_headers.append((b"vary", b"Origin"))
                        message = {**message, "headers": raw_headers}
                await send(message)

            await self.app(scope, app_receive, send_with_origin)
        finally:
            if sem is not None:
                sem.release()


# FastAPI app setup (no wildcard CORS; strict Host + chrome-extension Origin enforcement)
app = FastAPI(title="EchoX Local Recall Engine", version="0.1.0")
app.add_middleware(EchoXSecurityMiddleware)


def is_ollama_available() -> bool:
    """Check if local Ollama daemon is active and responsive (cached briefly to prevent probe floods)."""
    now = time.monotonic()
    with _ollama_status_lock:
        if _ollama_status_cache["value"] is not None and now < _ollama_status_cache["expires_at"]:
            return bool(_ollama_status_cache["value"])

    available = False
    try:
        from build_index import is_ollama_available as _ioa
        available = bool(_ioa())
    except Exception:
        try:
            resp = requests.get("http://localhost:11434/api/tags", timeout=1)
            available = resp.status_code == 200
        except Exception:
            available = False

    with _ollama_status_lock:
        _ollama_status_cache["value"] = available
        _ollama_status_cache["expires_at"] = now + OLLAMA_STATUS_CACHE_TTL_SEC
    return available


def local_hash_embed(texts: list[str], dim: int = MATRYOSHKA_DIM) -> np.ndarray:
    """Deterministic hash-based embedding fallback producing L2-normalized vectors."""
    try:
        from build_index import local_hash_embed as _lhe
        return _lhe(texts, dim=dim)
    except Exception:
        pass

    import hashlib
    embeddings = []
    for t in texts:
        h = hashlib.sha256(t.encode("utf-8")).digest()
        vec = np.zeros(dim, dtype=np.float32)
        for i in range(dim):
            byte_val = h[i % len(h)]
            vec[i] = ((byte_val ^ (i * 31 & 0xFF)) - 128) / 128.0
        norm = np.linalg.norm(vec)
        if norm > 0:
            vec = vec / norm
        embeddings.append(vec)
    return np.array(embeddings, dtype=np.float32)


# Index loading helper
brain_data: np.ndarray = np.zeros((0, MATRYOSHKA_DIM), dtype=np.float32)
tweets_data: list[dict[str, Any]] = []
meta_username: str = ""


def _sanitize_username(raw: str) -> str:
    candidate = (raw or "").strip().lstrip("@")
    if candidate and VALID_USERNAME_RE.fullmatch(candidate):
        return candidate
    return ""


def get_username() -> str:
    env_username = _sanitize_username(os.environ.get("ECHOX_USERNAME", ""))
    if env_username:
        return env_username
    return meta_username


def build_tweet_url(tweet_id: str, username: str) -> str:
    clean_id = str(tweet_id).strip()
    if username:
        return f"https://x.com/{username}/status/{clean_id}"
    return f"https://x.com/i/web/status/{clean_id}"


def load_brain() -> bool:
    """
    Loads echox_brain.npz, echox_tweets.json, and optional echox_meta.json from ECHOX_DATA_DIR
    (or ./data) at startup or lazily once built.
    """
    global brain_data, tweets_data, meta_username
    data_dir = get_data_dir()
    npz_path = os.path.join(data_dir, "echox_brain.npz")
    json_path = os.path.join(data_dir, "echox_tweets.json")
    meta_path = os.path.join(data_dir, "echox_meta.json")

    if os.path.exists(meta_path):
        try:
            with open(meta_path, "r", encoding="utf-8") as mf:
                meta = json.load(mf)
            if isinstance(meta, dict):
                meta_username = _sanitize_username(str(meta.get("username", "")))
        except Exception:
            pass

    if os.path.exists(npz_path) and os.path.exists(json_path):
        try:
            with np.load(npz_path) as npz:
                vectors = npz["vectors"].astype(np.float32)
            with open(json_path, "r", encoding="utf-8") as f:
                tweets = json.load(f)
            brain_data = vectors
            tweets_data = tweets
            return True
        except Exception:
            pass
    return False


# Attempt initial load
load_brain()


def embed_query(text: str) -> tuple[np.ndarray, str]:
    """
    Embed a query text using Ollama (if available) or local hash embedder.
    Returns (normalized_vector, backend_name).
    """
    if is_ollama_available():
        try:
            payload = {"model": EMBED_MODEL, "input": [text[:MAX_QUERY_TEXT_CHARS]]}
            resp = requests.post(OLLAMA_EMBED_URL, json=payload, timeout=10)
            if resp.status_code == 200:
                data = resp.json()
                raw_vec = None
                if "embeddings" in data and len(data["embeddings"]) > 0:
                    raw_vec = data["embeddings"][0]
                elif "embedding" in data:
                    raw_vec = data["embedding"]
                if raw_vec is not None:
                    q_vec = np.array(raw_vec[:MATRYOSHKA_DIM], dtype=np.float32)
                    norm = np.linalg.norm(q_vec)
                    q_vec = q_vec / max(float(norm), 1e-10)
                    return q_vec, "ollama"
        except Exception:
            pass

    vec = local_hash_embed([text[:MAX_QUERY_TEXT_CHARS]], dim=MATRYOSHKA_DIM)[0]
    return vec, "local_matryoshka_256"


class QueryReq(BaseModel):
    text: str = Field(..., min_length=1, max_length=MAX_QUERY_TEXT_CHARS)
    top_k: int = Field(default=3, ge=1, le=MAX_TOP_K)

    @field_validator("text")
    @classmethod
    def validate_non_blank_text(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("text must not be empty")
        return cleaned


@app.get("/health")
def health():
    if len(brain_data) == 0 or len(tweets_data) == 0:
        load_brain()
    dim_val = int(brain_data.shape[1]) if len(brain_data.shape) > 1 else MATRYOSHKA_DIM
    return {
        "status": "ok",
        "tweets_count": len(tweets_data),
        "dim": dim_val,
        "ollama_available": is_ollama_available(),
        "username": get_username(),
    }


@app.post("/recall")
def recall_past_self(req: QueryReq):
    if len(brain_data) == 0 or len(tweets_data) == 0:
        load_brain()

    username = get_username()
    q_vec, backend = embed_query(req.text)

    if len(brain_data) == 0 or len(tweets_data) == 0:
        return {"matches": [], "backend": backend, "username": username}

    scores = np.dot(brain_data, q_vec)
    bounded_top_k = max(1, min(int(req.top_k), MAX_TOP_K, len(brain_data)))
    top_indices = np.argsort(scores)[::-1][:bounded_top_k]

    results = []
    for idx in top_indices:
        t = tweets_data[int(idx)]
        results.append({
            "id": t["id"],
            "date": t["date"],
            "text": t["text"],
            "score": round(float(scores[idx]), 3),
            "url": build_tweet_url(t["id"], username),
        })
    return {"matches": results, "backend": backend, "username": username}


@app.post("/draft")
def generate_draft(req: QueryReq):
    recalled_res = recall_past_self(req)
    recalled = recalled_res["matches"]
    username = recalled_res.get("username", "")
    persona_label = f"@{username}" if username else "投稿者本人"

    past_context = "\n".join(
        [f"- ({m['date']}) {str(m['text'])[:MAX_PROMPT_SNIPPET_CHARS]}" for m in recalled]
    )
    bounded_input_text = req.text[:MAX_QUERY_TEXT_CHARS]

    prompt = f"""あなたは {persona_label} です。以下の「対象の投稿」に対する返信（または引用RT）の短いドラフトを1つ作成してください。
過去のあなた自身の思考ログを文脈として踏まえ、自然で少し洞察のあるトーン（100文字前後）にしてください。

【過去のあなたの関連思考ログ】
{past_context}

【対象の投稿】
{bounded_input_text}

【ドラフト】"""

    gen_backend = "fallback_contextual"
    draft_text = ""

    try:
        res = requests.post(
            OLLAMA_GEN_URL,
            json={
                "model": LLM_MODEL,
                "prompt": prompt,
                "stream": False,
                "options": {"num_predict": OLLAMA_NUM_PREDICT},
            },
            timeout=15,
        )
        if res.status_code == 200:
            resp_json = res.json()
            gen_text = resp_json.get("response", "").strip()
            if gen_text:
                draft_text = gen_text
                gen_backend = "ollama"
    except Exception:
        pass

    if not draft_text:
        if recalled:
            top_m = recalled[0]
            top_date = top_m.get("date", "")
            top_text = top_m.get("text", "")
            snippet = top_text if len(top_text) <= 35 else top_text[:35] + "…"
            date_prefix = f"{top_date}頃にも" if top_date else "以前"
            draft_text = f"これ、{date_prefix}考えていた「{snippet}」という感覚とすごく近いです。今の文脈で見直すと改めて深く刺さります。"
        else:
            draft_text = f"「{bounded_input_text[:30]}」という視点、とても共感します。過去の試行錯誤と重なる部分があり、改めて考えさせられます。"

    return {"draft": draft_text, "matches": recalled, "backend": gen_backend, "username": username}
