#!/usr/bin/env python3
import sys

sys.dont_write_bytecode = True

"""Build vector index and metadata cache from X archive (tweets.js) or markdown files for EchoX."""

import argparse
from datetime import datetime
import glob
import json
import os
import re
from typing import Any

import numpy as np
import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DATA_DIR = os.environ.get("ECHOX_DATA_DIR", os.path.join(BASE_DIR, "data"))
MD_DIR = os.environ.get("ECHOX_MD_DIR", os.path.expanduser("~/Documents/notebook_tweets"))
OLLAMA_URL = os.environ.get("OLLAMA_EMBED_URL", "http://localhost:11434/api/embed")
MODEL_NAME = os.environ.get("OLLAMA_EMBED_MODEL", "embeddinggemma-2")
MATRYOSHKA_DIM = 256


def _strip_ytd_prefix(raw_text: str) -> str:
    """Strip `window.YTD.<type>.partN = ` prefix from X archive JS files."""
    stripped = raw_text.lstrip()
    if stripped.startswith("window.YTD."):
        eq_idx = stripped.find("=")
        if eq_idx != -1:
            stripped = stripped[eq_idx + 1 :].lstrip()
    return stripped.rstrip(" ;\n\r\t") + ("" if not stripped.rstrip().endswith(";") else "")


def _parse_ytd_json(file_path: str) -> Any:
    with open(file_path, "r", encoding="utf-8") as f:
        content = f.read()
    stripped = content.lstrip()
    if stripped.startswith("window.YTD."):
        eq_idx = stripped.find("=")
        if eq_idx != -1:
            stripped = stripped[eq_idx + 1 :].strip()
    if stripped.endswith(";"):
        stripped = stripped[:-1].strip()
    return json.loads(stripped)


def _format_x_date(created_at: str) -> str:
    """Convert X archive date (`Mon May 11 09:15:00 +0000 2009`) or ISO date to `YYYY-MM-DD`."""
    raw = (created_at or "").strip()
    if not raw:
        return ""
    try:
        dt = datetime.strptime(raw, "%a %b %d %H:%M:%S %z %Y")
        return dt.strftime("%Y-%m-%d")
    except ValueError:
        pass
    if len(raw) >= 10 and re.match(r"^\d{4}-\d{2}-\d{2}", raw):
        return raw[:10]
    return raw[:10]


def _clean_tweet_text(text: str) -> str:
    clean_text = re.sub(r"https?://\S+", "", text)
    clean_text = re.sub(r"^(@\w+\s+)+", "", clean_text)
    return re.sub(r"\s+", " ", clean_text).strip()


def extract_username_from_account_js(account_js_path: str) -> str:
    """Extract X handle (without '@') from X archive account.js."""
    if not account_js_path or not os.path.isfile(account_js_path):
        return ""
    try:
        data = _parse_ytd_json(account_js_path)
        if isinstance(data, list) and data:
            first = data[0]
            account = first.get("account", first) if isinstance(first, dict) else {}
            username = str(account.get("username", "")).strip().lstrip("@")
            if re.fullmatch(r"[A-Za-z0-9_]{1,30}", username):
                return username
    except Exception as e:
        print(f"Warning: Failed to read username from {account_js_path}: {e}", file=sys.stderr)
    return ""


def discover_archive_files(archive_path: str) -> tuple[list[str], str]:
    """Locate tweets.js (or part files) and optional account.js inside an archive path."""
    if os.path.isfile(archive_path):
        parent = os.path.dirname(os.path.abspath(archive_path))
        account_candidates = [
            os.path.join(parent, "account.js"),
            os.path.join(parent, "sample_account.js"),
        ]
        account_js = next((p for p in account_candidates if os.path.isfile(p)), "")
        return [archive_path], account_js

    if not os.path.isdir(archive_path):
        return [], ""

    search_dirs = [os.path.join(archive_path, "data"), archive_path]
    tweet_files: list[str] = []
    account_js = ""

    for d in search_dirs:
        if not os.path.isdir(d):
            continue
        if not account_js:
            for name in ("account.js", "sample_account.js"):
                cand = os.path.join(d, name)
                if os.path.isfile(cand):
                    account_js = cand
                    break

        candidates = []
        for pattern in ("tweets.js", "tweets-part*.js", "sample_tweets.js", "tweet.js"):
            candidates.extend(sorted(glob.glob(os.path.join(d, pattern))))
        if candidates:
            # Deduplicate while preserving order
            seen = set()
            for c in candidates:
                if c not in seen:
                    seen.add(c)
                    tweet_files.append(c)
            break

    return tweet_files, account_js


def parse_x_archive_files(tweet_files: list[str]) -> list[dict]:
    """Parse X official archive tweets.js files into cleaned tweet dictionaries."""
    tweets: list[dict] = []
    seen_ids: set[str] = set()

    for fpath in tweet_files:
        try:
            items = _parse_ytd_json(fpath)
        except Exception as e:
            print(f"Warning: Failed to parse {fpath}: {e}", file=sys.stderr)
            continue

        if not isinstance(items, list):
            continue

        for entry in items:
            if not isinstance(entry, dict):
                continue
            t = entry.get("tweet", entry)
            if not isinstance(t, dict):
                continue

            tweet_id = str(t.get("id_str") or t.get("id") or "").strip()
            if not tweet_id or tweet_id in seen_ids:
                continue

            if t.get("retweeted") is True:
                continue

            raw_text = str(t.get("full_text") or t.get("text") or "").strip()
            if not raw_text or raw_text.startswith("RT @"):
                continue

            clean_text = _clean_tweet_text(raw_text)
            if len(clean_text) < 12:
                continue

            seen_ids.add(tweet_id)
            tweets.append(
                {
                    "id": tweet_id,
                    "date": _format_x_date(str(t.get("created_at", ""))),
                    "text": clean_text,
                    "raw_text": raw_text,
                }
            )

    return tweets


def parse_markdown_files(md_dir: str = MD_DIR) -> list[dict]:
    """Parse tweet markdown files in md_dir and extract cleaned tweet dictionaries."""
    files = sorted(glob.glob(os.path.join(md_dir, "tweets_*.md")))
    if not files:
        files = sorted(glob.glob(os.path.join(md_dir, "*.md")))
    tweets = []

    for fpath in files:
        try:
            with open(fpath, "r", encoding="utf-8") as f:
                content = f.read()
        except Exception as e:
            print(f"Warning: Failed to read {fpath}: {e}", file=sys.stderr)
            continue

        if re.search(r"\n-{20,}\n", content):
            blocks = re.split(r"\n-{20,}\n", content)
        else:
            blocks = re.split(r"\n(?=(?:#{1,6}\s*)?Tweet ID:\s*\d+)", content)
        for block in blocks:
            if not block.strip():
                continue

            m_id = re.search(r"^(?:#{4,5}\s*)?Tweet ID:\s*(\d+)", block, re.MULTILINE)
            if not m_id:
                continue
            tweet_id = m_id.group(1)

            m_date = re.search(r"^(?:\*\*)?投稿日時(?:\*\*)?\s*:\s*(?:\*\*)?\s*([^\n]+)", block, re.MULTILINE)
            date_str = m_date.group(1).strip() if m_date else ""

            if re.search(r"^(?:\*\*)?リツイート元(?:\*\*)?:", block, re.MULTILINE):
                continue

            m_text = re.search(
                r"^(?:\*\*)?本文(?:\*\*)?\s*:\s*(?:\*\*)?\s*(.*?)(?=\n(?:\*\*)?(?:URL|メディア|返信先|リツイート元|引用元)(?:\*\*)?\s*:|\Z)",
                block,
                re.DOTALL | re.MULTILINE,
            )
            if not m_text:
                continue

            text = m_text.group(1).strip()
            if text.startswith("RT @"):
                continue

            clean_text = _clean_tweet_text(text)
            if len(clean_text) < 12:
                continue

            tweets.append(
                {
                    "id": tweet_id,
                    "date": date_str[:10],
                    "text": clean_text,
                    "raw_text": text,
                }
            )

    return tweets


def local_hash_embed(texts: list[str], dim: int = MATRYOSHKA_DIM) -> np.ndarray:
    """Pure NumPy deterministic character n-gram (2-gram, 3-gram, 4-gram) signed feature hashing into dim dimensions."""
    if not texts:
        return np.empty((0, dim), dtype=np.float32)

    c1 = np.uint32(2654435761)
    c2 = np.uint32(2246822519)
    c3 = np.uint32(3266489917)

    embs = np.zeros((len(texts), dim), dtype=np.float32)
    for i, text in enumerate(texts):
        s = text.lower()
        arr = np.frombuffer(s.encode("utf-32-le"), dtype=np.uint32)
        n_chars = len(arr)
        hashes = []
        if n_chars >= 2:
            h2 = (arr[:-1] * c1 + arr[1:]) & np.uint32(0xFFFFFFFF)
            hashes.append(h2)
        if n_chars >= 3:
            h3 = (arr[:-2] * c1 + arr[1:-1] * c2 + arr[2:]) & np.uint32(0xFFFFFFFF)
            hashes.append(h3)
        if n_chars >= 4:
            h4 = (arr[:-3] * c1 + arr[1:-2] * c2 + arr[2:-1] * c3 + arr[3:]) & np.uint32(0xFFFFFFFF)
            hashes.append(h4)

        if hashes:
            h = np.concatenate(hashes)
            idx = (h % dim).astype(np.int64)
            sgn = np.where((h >> 31) & 1, 1.0, -1.0).astype(np.float32)
            b = np.bincount(idx, weights=sgn, minlength=dim)[:dim]
            embs[i] = b
        elif n_chars > 0:
            idx = int((arr[0] * c1 & np.uint32(0xFFFFFFFF)) % dim)
            embs[i, idx] = 1.0

    norms = np.linalg.norm(embs, axis=1, keepdims=True)
    embs = embs / np.clip(norms, 1e-10, None)
    return embs.astype(np.float32)


def is_ollama_available() -> bool:
    """Check if Ollama service is reachable and has MODEL_NAME or forced via ECHOX_BACKEND."""
    try:
        resp = requests.get("http://localhost:11434/api/tags", timeout=2.0)
        if resp.status_code == 200:
            data = resp.json()
            models = [m.get("name", "") for m in data.get("models", [])]
            return any(MODEL_NAME in m for m in models) or os.environ.get("ECHOX_BACKEND") == "ollama"
    except Exception:
        if os.environ.get("ECHOX_BACKEND") == "ollama":
            return True
    return False


def embed_batches(tweets: list[dict], batch_size: int = 256) -> np.ndarray:
    """Embed tweets using Ollama in batches or fallback to fast deterministic local_hash_embed."""
    if not tweets:
        return np.empty((0, MATRYOSHKA_DIM), dtype=np.float16)

    texts = [t["text"] for t in tweets]
    if is_ollama_available():
        print(f"Ollama detected. Generating embeddings with model '{MODEL_NAME}' in batches of {batch_size}...")
        vectors = []
        total = len(texts)
        for i in range(0, total, batch_size):
            batch = texts[i : i + batch_size]
            print(f"Embedding進捗: {i}/{total} ({i/total*100:.1f}%) - バッチ {len(batch)} 件処理中...", flush=True)
            try:
                resp = requests.post(
                    OLLAMA_URL,
                    json={"model": MODEL_NAME, "input": batch},
                    timeout=180,
                )
                resp.raise_for_status()
                data = resp.json()
                embeddings = np.array(data["embeddings"], dtype=np.float32)
                if embeddings.shape[1] > MATRYOSHKA_DIM:
                    embeddings = embeddings[:, :MATRYOSHKA_DIM]
                norms = np.linalg.norm(embeddings, axis=1, keepdims=True)
                embeddings = embeddings / np.clip(norms, 1e-10, None)
                vectors.append(embeddings.astype(np.float16))
            except Exception as e:
                print(f"Ollama batch at {i} failed ({e}), retrying in smaller chunks...", file=sys.stderr)
                sub_vecs = []
                sub_size = 64
                for sub_i in range(0, len(batch), sub_size):
                    sub_batch = batch[sub_i : sub_i + sub_size]
                    try:
                        sub_resp = requests.post(
                            OLLAMA_URL,
                            json={"model": MODEL_NAME, "input": sub_batch},
                            timeout=180,
                        )
                        sub_resp.raise_for_status()
                        sub_data = sub_resp.json()
                        sub_embs = np.array(sub_data["embeddings"], dtype=np.float32)
                        if sub_embs.shape[1] > MATRYOSHKA_DIM:
                            sub_embs = sub_embs[:, :MATRYOSHKA_DIM]
                        sub_norms = np.linalg.norm(sub_embs, axis=1, keepdims=True)
                        sub_embs = sub_embs / np.clip(sub_norms, 1e-10, None)
                        sub_vecs.append(sub_embs.astype(np.float16))
                    except Exception as sub_e:
                        print(
                            f"Sub-batch also failed at index {i + sub_i}: {sub_e}. Falling back to local_hash_embed for this chunk...",
                            file=sys.stderr,
                        )
                        sub_vecs.append(local_hash_embed(sub_batch, dim=MATRYOSHKA_DIM).astype(np.float16))
                vectors.append(np.vstack(sub_vecs))
        print(f"Embedding進捗: {total}/{total} (100.0%) - 全ての埋め込み完了！", flush=True)
        return np.vstack(vectors).astype(np.float16)
    else:
        print(f"Ollama is not active or '{MODEL_NAME}' is unavailable. Using fast deterministic local_hash_embed...")
        embs = local_hash_embed(texts, dim=MATRYOSHKA_DIM)
        return embs.astype(np.float16)


def build_and_save(
    tweets: list[dict],
    output_dir: str = DEFAULT_DATA_DIR,
    username: str = "",
    source: str = "",
) -> tuple[str, str, str]:
    """Generate embeddings and save echox_brain.npz, echox_tweets.json, and echox_meta.json."""
    os.makedirs(output_dir, exist_ok=True)
    vectors = embed_batches(tweets)

    npz_path = os.path.join(output_dir, "echox_brain.npz")
    json_path = os.path.join(output_dir, "echox_tweets.json")
    meta_path = os.path.join(output_dir, "echox_meta.json")

    np.savez_compressed(npz_path, vectors=vectors)
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(tweets, f, ensure_ascii=False, indent=2)

    meta = {
        "username": username.strip().lstrip("@"),
        "source": source,
        "tweets_count": len(tweets),
        "dim": MATRYOSHKA_DIM,
    }
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)

    return npz_path, json_path, meta_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build EchoX vector index from X official archive (tweets.js) or markdown files."
    )
    parser.add_argument(
        "--archive",
        help="Path to extracted X archive directory or tweets.js file",
    )
    parser.add_argument(
        "--markdown",
        help=f"Path to markdown tweets directory (default fallback: {MD_DIR})",
    )
    parser.add_argument(
        "--output-dir",
        default=DEFAULT_DATA_DIR,
        help=f"Directory to write echox_brain.npz and echox_tweets.json (default: {DEFAULT_DATA_DIR})",
    )
    parser.add_argument(
        "--username",
        default=os.environ.get("ECHOX_USERNAME", ""),
        help="Your X handle without '@' (auto-detected from account.js when available)",
    )
    args = parser.parse_args(argv)

    username = (args.username or "").strip().lstrip("@")
    source = ""
    tweets: list[dict] = []

    if args.archive:
        tweet_files, account_js = discover_archive_files(args.archive)
        if not tweet_files:
            print(f"Error: No tweets.js found under {args.archive}", file=sys.stderr)
            return 1
        if not username and account_js:
            username = extract_username_from_account_js(account_js)
        print(f"Parsing X archive from: {', '.join(tweet_files)}")
        tweets = parse_x_archive_files(tweet_files)
        source = "x_archive"
    else:
        md_dir = args.markdown or MD_DIR
        print(f"Parsing markdown tweets from: {md_dir}")
        tweets = parse_markdown_files(md_dir)
        source = "markdown"

    print(f"Successfully parsed {len(tweets)} tweets.")
    if username:
        print(f"Detected X username: @{username}")

    npz_path, json_path, meta_path = build_and_save(
        tweets,
        output_dir=args.output_dir,
        username=username,
        source=source,
    )
    print(f"Saved vector embeddings to {npz_path}")
    print(f"Saved tweet metadata to {json_path}")
    print(f"Saved index metadata to {meta_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
