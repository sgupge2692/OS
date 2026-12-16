from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from core.config import Settings
from core.llm import (
    LLMConnectionError,
    LLMError,
    LLMResponseError,
    LLMTimeoutError,
    OllamaProvider,
    provider_from_settings,
)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        return

    def _send(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/api/version":
            self._send({"version": "0.33.3"})
        elif self.path == "/api/tags":
            self._send(
                {
                    "models": [
                        {
                            "name": "qwen2.5-coder:14b",
                            "size": 8_988_124_298,
                            "modified_at": "2026-09-14T23:05:39Z",
                            "details": {
                                "parameter_size": "14.8B",
                                "quantization_level": "Q4_K_M",
                                "family": "qwen2",
                                "context_length": 32768,
                            },
                            "capabilities": ["completion", "tools", "insert"],
                        }
                    ]
                }
            )
        elif self.path == "/api/ps":
            self._send(
                {
                    "models": [
                        {
                            "name": "qwen2.5-coder:14b",
                            "size": 9_000_000_000,
                            "size_vram": 8_500_000_000,
                            "expires_at": "2026-12-16T00:00:00Z",
                        }
                    ]
                }
            )
        elif self.path == "/api/slow":
            time.sleep(1.5)
            self._send({"ok": True})
        else:
            self._send({"error": "not found"}, status=404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        payload = json.loads(self.rfile.read(length) or b"{}")
        if self.path == "/api/show":
            self._send(
                {
                    "details": {
                        "family": "qwen2",
                        "parameter_size": "14.8B",
                        "quantization_level": "Q4_K_M",
                    },
                    "capabilities": ["completion", "tools"],
                    "license": "Apache License 2.0",
                    "modified_at": "2026-09-14T23:05:39Z",
                }
            )
        elif self.path == "/api/chat":
            if payload.get("model") == "broken-json":
                self._send({"message": {"content": "not json"}, "model": "broken-json"})
                return
            self._send(
                {
                    "model": payload.get("model"),
                    "message": {
                        "content": "結果です",
                        "tool_calls": [
                            {
                                "function": {
                                    "name": "read_file",
                                    "arguments": '{"path": "README.md"}',
                                }
                            }
                        ],
                    },
                    "done_reason": "stop",
                    "total_duration": 2_000_000_000,
                    "load_duration": 500_000_000,
                    "prompt_eval_count": 20,
                    "eval_count": 10,
                    "eval_duration": 1_000_000_000,
                }
            )
        else:
            self._send({"error": "not found"}, status=404)


@pytest.fixture
def ollama_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def provider(base_url: str, **kwargs) -> OllamaProvider:
    return OllamaProvider(base_url, timeout_sec=5, max_tokens=256, **kwargs)


def test_health_and_models(ollama_server):
    client = provider(ollama_server)
    health = client.health()
    assert health["ok"] is True
    assert health["version"] == "0.33.3"
    assert health["model_count"] == 1

    models = client.list_models()
    assert models[0].name == "qwen2.5-coder:14b"
    assert models[0].parameter_size == "14.8B"
    assert models[0].context_length == 32768
    assert "tools" in models[0].capabilities


def test_show_model_includes_license(ollama_server):
    data = provider(ollama_server).show_model("qwen2.5-coder:14b")
    assert data["license"] == "Apache License 2.0"
    assert data["family"] == "qwen2"


def test_chat_metrics_and_tool_calls(ollama_server):
    result = provider(ollama_server).chat(
        "qwen2.5-coder:14b", [{"role": "user", "content": "hello"}]
    )
    assert result.content == "結果です"
    assert result.tool_calls == [{"name": "read_file", "arguments": {"path": "README.md"}}]
    assert result.metrics["eval_count"] == 10
    assert result.metrics["tokens_per_sec"] == 10.0


def test_json_chat_rejects_invalid_json(ollama_server):
    with pytest.raises(LLMResponseError):
        provider(ollama_server).json_chat(
            "broken-json", [{"role": "user", "content": "hello"}]
        )


def test_connection_error_is_safe():
    client = OllamaProvider("http://127.0.0.1:1", timeout_sec=1)
    with pytest.raises(LLMConnectionError):
        client.health()


def test_timeout_is_reported(ollama_server):
    client = provider(ollama_server)
    with pytest.raises(LLMTimeoutError):
        client._request("GET", "/api/slow", timeout=0.2)


def test_non_loopback_is_rejected():
    with pytest.raises(LLMError):
        OllamaProvider("http://192.168.1.10:11434")
    OllamaProvider("http://192.168.1.10:11434", allow_remote=True)


def test_provider_respects_disabled_setting(tmp_path):
    cfg = Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
        llm_enabled=False,
    )
    with pytest.raises(LLMError):
        provider_from_settings(cfg)
