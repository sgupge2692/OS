"""ローカル LLM Provider。

Ollama を優先し、stdlib の urllib だけで接続する。有料 API やクラウドへの
自動フォールバックは行わない。既定では loopback の Ollama のみ許可する。
"""

from __future__ import annotations

import json
import platform
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Protocol

from core.config import Settings

MAX_RESPONSE_BYTES = 8 * 1024 * 1024
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
DEFAULT_NUM_CTX = 8192


class LLMError(Exception):
    """LLM Provider の基底エラー。"""


class LLMDisabledError(LLMError):
    """LLM が無効化されている。"""


class LLMConnectionError(LLMError):
    """Ollama に接続できない。"""


class LLMTimeoutError(LLMError):
    """推論・接続がタイムアウトした。"""


class LLMResponseError(LLMError):
    """応答が不正、または HTTP エラー。"""


@dataclass(frozen=True)
class ModelInfo:
    name: str
    size_bytes: int
    parameter_size: str
    quantization: str
    family: str
    context_length: int | None
    capabilities: tuple[str, ...] = ()
    modified_at: str | None = None

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "size_bytes": self.size_bytes,
            "size_gb": round(self.size_bytes / 1_000_000_000, 2),
            "parameter_size": self.parameter_size,
            "quantization": self.quantization,
            "family": self.family,
            "context_length": self.context_length,
            "capabilities": list(self.capabilities),
            "modified_at": self.modified_at,
        }


@dataclass
class ChatResult:
    model: str
    content: str
    tool_calls: list[dict] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)
    done_reason: str | None = None

    def to_dict(self) -> dict:
        return {
            "model": self.model,
            "content": self.content,
            "tool_calls": list(self.tool_calls),
            "metrics": dict(self.metrics),
            "done_reason": self.done_reason,
        }


class LLMProvider(Protocol):
    name: str

    def health(self) -> dict: ...

    def list_models(self) -> list[ModelInfo]: ...

    def show_model(self, model: str) -> dict: ...

    def chat(
        self,
        model: str,
        messages: list[dict],
        *,
        tools: list[dict] | None = None,
        json_mode: bool = False,
        options: dict | None = None,
        timeout: float | None = None,
    ) -> ChatResult: ...

    def running_models(self) -> list[dict]: ...


def _is_loopback(base_url: str) -> bool:
    parsed = urllib.parse.urlsplit(base_url)
    host = (parsed.hostname or "").lower()
    return host in LOOPBACK_HOSTS


class OllamaProvider:
    name = "ollama"

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:11434",
        *,
        timeout_sec: float = 120.0,
        max_tokens: int = 2048,
        allow_remote: bool = False,
    ) -> None:
        parsed = urllib.parse.urlsplit(base_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise LLMError(f"不正な Ollama URL です: {base_url}")
        if not allow_remote and not _is_loopback(base_url):
            raise LLMError("既定では loopback の Ollama のみ利用できます")
        self.base_url = base_url.rstrip("/")
        self.timeout_sec = timeout_sec
        self.max_tokens = max_tokens

    def _request(
        self,
        method: str,
        path: str,
        payload: dict | None = None,
        *,
        timeout: float | None = None,
    ) -> dict:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            method=method,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout or self.timeout_sec) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1)
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise LLMResponseError("Ollama の応答が大きすぎます")
        except urllib.error.HTTPError as exc:
            detail = exc.read(2000).decode("utf-8", errors="replace")
            raise LLMResponseError(f"Ollama HTTP {exc.code}: {detail}") from exc
        except TimeoutError as exc:
            raise LLMTimeoutError("Ollama の応答がタイムアウトしました") from exc
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, TimeoutError):
                raise LLMTimeoutError("Ollama の接続がタイムアウトしました") from exc
            raise LLMConnectionError(f"Ollama に接続できません: {reason}") from exc
        try:
            decoded = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise LLMResponseError("Ollama の応答を JSON として解析できません") from exc
        if not isinstance(decoded, dict):
            raise LLMResponseError("Ollama の応答がオブジェクトではありません")
        return decoded

    def health(self) -> dict:
        started = time.perf_counter()
        version = None
        try:
            version = self._request("GET", "/api/version").get("version")
        except LLMResponseError:
            pass
        models = self.list_models()
        return {
            "ok": True,
            "provider": self.name,
            "base_url": self.base_url,
            "version": version,
            "model_count": len(models),
            "latency_ms": int((time.perf_counter() - started) * 1000),
        }

    def list_models(self) -> list[ModelInfo]:
        data = self._request("GET", "/api/tags")
        models: list[ModelInfo] = []
        for item in data.get("models") or []:
            if not isinstance(item, dict):
                continue
            details = item.get("details") if isinstance(item.get("details"), dict) else {}
            models.append(
                ModelInfo(
                    name=str(item.get("name") or item.get("model") or ""),
                    size_bytes=int(item.get("size") or 0),
                    parameter_size=str(details.get("parameter_size") or "-"),
                    quantization=str(details.get("quantization_level") or "-"),
                    family=str(details.get("family") or "-"),
                    context_length=(
                        int(details["context_length"])
                        if details.get("context_length") is not None
                        else None
                    ),
                    capabilities=tuple(str(cap) for cap in item.get("capabilities") or []),
                    modified_at=item.get("modified_at"),
                )
            )
        return sorted(models, key=lambda model: model.name)

    def show_model(self, model: str) -> dict:
        data = self._request("POST", "/api/show", {"model": model})
        details = data.get("details") if isinstance(data.get("details"), dict) else {}
        return {
            "model": model,
            "family": details.get("family"),
            "parameter_size": details.get("parameter_size"),
            "quantization": details.get("quantization_level"),
            "capabilities": list(data.get("capabilities") or []),
            "license": data.get("license"),
            "modified_at": data.get("modified_at"),
        }

    def running_models(self) -> list[dict]:
        data = self._request("GET", "/api/ps")
        result = []
        for item in data.get("models") or []:
            if not isinstance(item, dict):
                continue
            result.append(
                {
                    "name": item.get("name") or item.get("model"),
                    "size_bytes": int(item.get("size") or 0),
                    "size_vram_bytes": int(item.get("size_vram") or 0),
                    "expires_at": item.get("expires_at"),
                }
            )
        return result

    def chat(
        self,
        model: str,
        messages: list[dict],
        *,
        tools: list[dict] | None = None,
        json_mode: bool = False,
        options: dict | None = None,
        timeout: float | None = None,
    ) -> ChatResult:
        if not model:
            raise LLMError("モデル名が指定されていません")
        if not messages:
            raise LLMError("messages が空です")
        merged_options = {"num_predict": self.max_tokens, "num_ctx": DEFAULT_NUM_CTX}
        if options:
            merged_options.update(options)
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
            "options": merged_options,
        }
        if tools:
            payload["tools"] = tools
        if json_mode:
            payload["format"] = "json"
        started = time.perf_counter()
        data = self._request("POST", "/api/chat", payload, timeout=timeout)
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        message = data.get("message") if isinstance(data.get("message"), dict) else {}
        tool_calls = _normalize_tool_calls(message.get("tool_calls"))
        eval_count = int(data.get("eval_count") or 0)
        eval_duration = int(data.get("eval_duration") or 0)
        metrics = {
            "wall_ms": elapsed_ms,
            "total_duration_ms": _ns_to_ms(data.get("total_duration")),
            "load_duration_ms": _ns_to_ms(data.get("load_duration")),
            "prompt_eval_count": int(data.get("prompt_eval_count") or 0),
            "eval_count": eval_count,
            "tokens_per_sec": (
                round(eval_count / (eval_duration / 1_000_000_000), 2)
                if eval_duration > 0
                else None
            ),
        }
        return ChatResult(
            model=str(data.get("model") or model),
            content=str(message.get("content") or ""),
            tool_calls=tool_calls,
            metrics=metrics,
            done_reason=data.get("done_reason"),
        )

    def json_chat(
        self,
        model: str,
        messages: list[dict],
        *,
        options: dict | None = None,
        timeout: float | None = None,
    ) -> tuple[Any, ChatResult]:
        result = self.chat(
            model,
            messages,
            json_mode=True,
            options=options,
            timeout=timeout,
        )
        try:
            parsed = json.loads(result.content)
        except json.JSONDecodeError as exc:
            raise LLMResponseError("モデル出力が JSON ではありません") from exc
        return parsed, result


def _ns_to_ms(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(int(value) / 1_000_000)
    except (TypeError, ValueError):
        return None


def _normalize_tool_calls(raw: Any) -> list[dict]:
    calls: list[dict] = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        function = item.get("function") if isinstance(item.get("function"), dict) else {}
        arguments = function.get("arguments", {})
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except json.JSONDecodeError:
                arguments = {}
        calls.append(
            {
                "name": str(function.get("name") or ""),
                "arguments": arguments if isinstance(arguments, dict) else {},
            }
        )
    return calls


def provider_from_settings(settings: Settings, *, allow_remote: bool = False) -> OllamaProvider:
    if not settings.llm_enabled:
        raise LLMDisabledError("LLM が無効化されています")
    return OllamaProvider(
        settings.ollama_base_url,
        timeout_sec=settings.llm_timeout_sec,
        max_tokens=settings.llm_max_tokens,
        allow_remote=allow_remote,
    )


def system_memory() -> dict:
    """OS のメモリ情報を読み取る。取得できない場合は available=False。"""
    try:
        if platform.system() == "Darwin":
            return _darwin_memory()
        return _linux_memory()
    except (OSError, ValueError, IndexError):
        return {"available": False}


def _darwin_memory() -> dict:
    total = subprocess.run(
        ["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=2, check=False
    )
    pages = subprocess.run(
        ["vm_stat"], capture_output=True, text=True, timeout=2, check=False
    )
    if total.returncode != 0 or pages.returncode != 0:
        return {"available": False}
    page_size = 16384
    stats: dict[str, int] = {}
    for line in pages.stdout.splitlines():
        if "page size of" in line:
            digits = "".join(ch for ch in line if ch.isdigit())
            if digits:
                page_size = int(digits)
            continue
        key, _, value = line.partition(":")
        if not value:
            continue
        try:
            stats[key.strip()] = int(value.strip().rstrip("."))
        except ValueError:
            continue
    free = stats.get("Pages free", 0) + stats.get("Pages inactive", 0)
    return {
        "available": True,
        "total_bytes": int(total.stdout.strip()),
        "free_bytes": free * page_size,
        "page_size": page_size,
    }


def _linux_memory() -> dict:
    info: dict[str, int] = {}
    with open("/proc/meminfo", encoding="utf-8") as handle:
        for line in handle:
            key, _, value = line.partition(":")
            try:
                info[key.strip()] = int(value.strip().split()[0]) * 1024
            except (ValueError, IndexError):
                continue
    if "MemTotal" not in info:
        return {"available": False}
    return {
        "available": True,
        "total_bytes": info["MemTotal"],
        "free_bytes": info.get("MemAvailable", info.get("MemFree", 0)),
    }
