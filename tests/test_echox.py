import importlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import numpy as np

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

build_index = importlib.import_module("build_index")
server = importlib.import_module("server")


class TestEchoX(unittest.TestCase):
    def setUp(self):
        server.reset_security_state()

    def test_parse_sample_x_archive_and_account(self):
        examples_dir = ROOT_DIR / "examples"
        tweet_files, account_js = build_index.discover_archive_files(str(examples_dir))
        self.assertTrue(tweet_files, "sample_tweets.js must be discovered")
        self.assertTrue(account_js, "sample_account.js must be discovered")

        username = build_index.extract_username_from_account_js(account_js)
        self.assertEqual(username, "demo_user")

        tweets = build_index.parse_x_archive_files(tweet_files)
        # 6 entries in sample_tweets.js, 1 is an RT so 5 must remain
        self.assertEqual(len(tweets), 5)
        ids = [t["id"] for t in tweets]
        self.assertNotIn("1000000000000000005", ids)
        self.assertEqual(tweets[0]["date"], "2009-05-11")
        # URL should be stripped from cleaned text
        last_tweet = [t for t in tweets if t["id"] == "1000000000000000006"][0]
        self.assertNotIn("https://example.com", last_tweet["text"])

    def test_parse_markdown_formats_and_multiline(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            md_path = Path(tmpdir) / "tweets_sample.md"
            md_path.write_text(
                "\n".join(
                    [
                        "#### Tweet ID: 1111111111111111111",
                        "投稿日時: 2024-05-01 12:00:00",
                        "本文: これは1行目です。",
                        "これは2行目の本文です。",
                        "URL: https://x.com/example/status/1111111111111111111",
                        "--------------------",
                        "Tweet ID: 2222222222222222222",
                        "**投稿日時**: 2024-06-02 09:30:00",
                        "**本文**: RT @other: リツイートは除外されるべきです。",
                        "--------------------",
                        "Tweet ID: 3333333333333333333",
                        "投稿日時: 2024-07-03 18:45:00",
                        "本文: 短い",
                    ]
                ),
                encoding="utf-8",
            )
            tweets = build_index.parse_markdown_files(tmpdir)
            self.assertEqual(len(tweets), 1)
            self.assertEqual(tweets[0]["id"], "1111111111111111111")
            self.assertEqual(tweets[0]["date"], "2024-05-01")
            self.assertIn("これは2行目の本文です。", tweets[0]["text"])

    def test_local_hash_embed_normalization(self):
        texts = [
            "検索エンジンのUXについて考えてみる",
            "マトリョーシカ表現で256次元に圧縮する",
        ]
        vecs = build_index.local_hash_embed(texts, dim=256)
        self.assertEqual(vecs.shape, (2, 256))
        self.assertEqual(vecs.dtype, np.float32)
        norms = np.linalg.norm(vecs, axis=1)
        np.testing.assert_allclose(norms, np.ones(2), atol=1e-5)

    def test_build_and_server_endpoints_with_isolated_data_dir(self):
        examples_dir = ROOT_DIR / "examples"
        tweet_files, account_js = build_index.discover_archive_files(str(examples_dir))
        username = build_index.extract_username_from_account_js(account_js)
        tweets = build_index.parse_x_archive_files(tweet_files)

        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.object(build_index, "is_ollama_available", return_value=False):
                npz_path, json_path, meta_path = build_index.build_and_save(
                    tweets,
                    output_dir=tmpdir,
                    username=username,
                    source="x_archive",
                )
            self.assertTrue(os.path.exists(npz_path))
            self.assertTrue(os.path.exists(json_path))
            self.assertTrue(os.path.exists(meta_path))

            with patch.dict("os.environ", {"ECHOX_DATA_DIR": tmpdir, "ECHOX_API_TOKEN": "test-local-token"}, clear=False):
                with patch.object(server, "is_ollama_available", return_value=False):
                    loaded = server.load_brain()
                    self.assertTrue(loaded)

                    client = TestClient(server.app, base_url="http://127.0.0.1:8000")

                    res_health = client.get("/health")
                    self.assertEqual(res_health.status_code, 200)
                    health_data = res_health.json()
                    self.assertEqual(health_data["status"], "ok")
                    self.assertEqual(health_data["tweets_count"], 5)
                    self.assertEqual(health_data["username"], "demo_user")

                    res_recall = client.post(
                        "/recall",
                        json={"text": "検索UXと外部脳について", "top_k": 3},
                        headers={"X-EchoX-Token": "test-local-token"},
                    )
                    self.assertEqual(res_recall.status_code, 200)
                    recall_data = res_recall.json()
                    self.assertEqual(recall_data["username"], "demo_user")
                    self.assertEqual(len(recall_data["matches"]), 3)
                    self.assertTrue(
                        recall_data["matches"][0]["url"].startswith("https://x.com/demo_user/status/")
                    )

                    res_draft = client.post(
                        "/draft",
                        json={"text": "検索UXと外部脳について", "top_k": 2},
                        headers={"X-EchoX-Token": "test-local-token"},
                    )
                    self.assertEqual(res_draft.status_code, 200)
                    draft_data = res_draft.json()
                    self.assertEqual(draft_data["username"], "demo_user")
                    self.assertTrue(len(draft_data["draft"]) > 0)
                    self.assertEqual(draft_data["backend"], "fallback_contextual")

    def test_env_username_overrides_meta_username(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.dict(
                "os.environ",
                {"ECHOX_DATA_DIR": tmpdir, "ECHOX_USERNAME": "@custom_handle"},
                clear=False,
            ):
                self.assertEqual(server.get_username(), "custom_handle")
                self.assertEqual(
                    server.build_tweet_url("12345", server.get_username()),
                    "https://x.com/custom_handle/status/12345",
                )


if __name__ == "__main__":
    unittest.main()
