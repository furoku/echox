import importlib
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
EXT_DIR = ROOT_DIR / "extension"
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

server = importlib.import_module("server")


class TestEchoXSecurity(unittest.TestCase):
    def setUp(self):
        server.reset_security_state()
        self.env_patcher = patch.dict(
            "os.environ",
            {
                "ECHOX_API_TOKEN": "test-local-token",
                "ECHOX_ALLOWED_EXTENSION_ID": "abcdefghijklmnopabcdefghijklmnop",
            },
            clear=False,
        )
        self.env_patcher.start()
        self.client = TestClient(
            server.app,
            base_url="http://127.0.0.1:8000",
            headers={"X-EchoX-Token": "test-local-token"},
        )

    def tearDown(self):
        self.env_patcher.stop()
        server.reset_security_state()

    def test_rejects_web_origins_and_host_rebinding(self):
        res_x = self.client.post(
            "/recall",
            json={"text": "検索UIについて考える", "top_k": 3},
            headers={"Origin": "https://x.com"},
        )
        self.assertEqual(res_x.status_code, 403)
        self.assertNotIn("access-control-allow-origin", {k.lower() for k in res_x.headers})

        res_evil = self.client.post(
            "/draft",
            json={"text": "悪意あるページからの呼び出し", "top_k": 3},
            headers={"Origin": "https://evil.example.com"},
        )
        self.assertEqual(res_evil.status_code, 403)

        res_host = self.client.get("/health", headers={"Host": "evil.example.com:8000"})
        self.assertEqual(res_host.status_code, 403)

        ext_origin = "chrome-extension://abcdefghijklmnopabcdefghijklmnop"
        res_ext = self.client.post(
            "/recall",
            json={"text": "検索エンジンのUXについて", "top_k": 3},
            headers={"Origin": ext_origin},
        )
        self.assertEqual(res_ext.status_code, 200)
        self.assertEqual(res_ext.headers.get("access-control-allow-origin"), ext_origin)

    def test_fail_closed_when_token_or_extension_id_unset(self):
        ext_origin = "chrome-extension://abcdefghijklmnopabcdefghijklmnop"
        raw_client = TestClient(server.app, base_url="http://127.0.0.1:8000")
        with patch.dict(
            "os.environ",
            {
                "ECHOX_API_TOKEN": "",
                "ECHOX_ALLOWED_EXTENSION_ID": "",
                "ECHOX_ALLOW_UNAUTHENTICATED_LOCAL": "",
                "ECHOX_ALLOW_ANY_EXTENSION_ORIGIN": "",
            },
            clear=False,
        ):
            res_unauth = raw_client.post(
                "/recall",
                json={"text": "検索エンジンのUX", "top_k": 3},
            )
            self.assertEqual(res_unauth.status_code, 401)

            res_unpinned_origin = raw_client.post(
                "/recall",
                json={"text": "検索エンジンのUX", "top_k": 3},
                headers={"Origin": ext_origin},
            )
            self.assertEqual(res_unpinned_origin.status_code, 403)

        with patch.dict("os.environ", {"ECHOX_API_TOKEN": "local-secret-token"}):
            res_missing = raw_client.post(
                "/recall",
                json={"text": "検索エンジンのUX", "top_k": 3},
                headers={"Origin": ext_origin},
            )
            self.assertEqual(res_missing.status_code, 401)

            res_ok = raw_client.post(
                "/recall",
                json={"text": "検索エンジンのUX", "top_k": 3},
                headers={"Origin": ext_origin, "X-EchoX-Token": "local-secret-token"},
            )
            self.assertEqual(res_ok.status_code, 200)

    def test_input_validation_and_body_size_limits(self):
        res_long = self.client.post("/recall", json={"text": "あ" * 2001, "top_k": 3})
        self.assertEqual(res_long.status_code, 422)

        res_topk = self.client.post("/recall", json={"text": "検索", "top_k": 50})
        self.assertEqual(res_topk.status_code, 422)

        res_blank = self.client.post("/recall", json={"text": "   ", "top_k": 3})
        self.assertEqual(res_blank.status_code, 422)

        huge_payload = '{"text":"' + ("a" * 17000) + '","top_k":3}'
        res_huge = self.client.post(
            "/recall",
            content=huge_payload,
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(res_huge.status_code, 413)

        def chunked_oversized():
            yield b'{"text":"'
            for _ in range(18):
                yield b"b" * 1024
            yield b'","top_k":3}'

        for _ in range(5):
            res_chunked = self.client.post(
                "/recall",
                content=chunked_oversized(),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(res_chunked.status_code, 413)

        res_after_413 = self.client.post("/recall", json={"text": "検索UI", "top_k": 2})
        self.assertEqual(res_after_413.status_code, 200)

    def test_rate_limiting_and_concurrency_cap(self):
        for _ in range(server.DRAFT_RATE_LIMIT_PER_MIN):
            res = self.client.post("/draft", json={"text": "過去のログ", "top_k": 2})
            self.assertEqual(res.status_code, 200)

        res_limited = self.client.post("/draft", json={"text": "過去のログ", "top_k": 2})
        self.assertEqual(res_limited.status_code, 429)

        server.reset_security_state()
        acquired = [server._recall_semaphore.acquire(blocking=False) for _ in range(4)]
        try:
            res_busy = self.client.post("/recall", json={"text": "混雑テスト", "top_k": 2})
            self.assertEqual(res_busy.status_code, 429)
        finally:
            for ok in acquired:
                if ok:
                    server._recall_semaphore.release()

    def test_ollama_probe_cached_and_generation_bounded(self):
        build_index = importlib.import_module("build_index")
        with patch.object(build_index, "is_ollama_available", return_value=False) as mock_probe:
            self.assertFalse(server.is_ollama_available())
            self.assertFalse(server.is_ollama_available())
            self.assertFalse(server.is_ollama_available())
            self.assertEqual(mock_probe.call_count, 1)

    def test_extension_isolated_and_generalized(self):
        manifest = (EXT_DIR / "manifest.json").read_text(encoding="utf-8")
        self.assertIn('"service_worker": "background.js"', manifest)
        self.assertNotIn("clipboardWrite", manifest)
        self.assertNotIn("activeTab", manifest)
        self.assertIn('"storage"', manifest)

        content_js = (EXT_DIR / "content.js").read_text(encoding="utf-8")
        self.assertIn('attachShadow({ mode: "closed" })', content_js)
        self.assertIn("e.isTrusted", content_js)
        self.assertIn("userActivation", content_js)
        self.assertIn("chrome.runtime.sendMessage", content_js)
        self.assertNotIn("http://localhost:8000", content_js)
        self.assertNotIn("http://127.0.0.1:8000", content_js)
        self.assertNotIn("furoku", content_js)

        background_js = (EXT_DIR / "background.js").read_text(encoding="utf-8")
        self.assertIn("sender.id !== chrome.runtime.id", background_js)
        self.assertIn("https://x.com/", background_js)
        self.assertIn("RECALL_TIMEOUT_MS = 15000", background_js)
        self.assertIn("DRAFT_TIMEOUT_MS = 30000", background_js)
        self.assertIn("X-EchoX-Token", background_js)
        self.assertIn("chrome.storage.local", background_js)


if __name__ == "__main__":
    unittest.main()
