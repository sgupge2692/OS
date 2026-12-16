"""Local LLM Provider の CLI。"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime

from core.config import Settings
from core.llm import (
    LLMError,
    ModelInfo,
    OllamaProvider,
    provider_from_settings,
    system_memory,
)

BENCH_CASES = (
    {
        "name": "japanese",
        "prompt": "RyotaOSの目的を日本語で40字以内に要約してください。",
        "json": False,
    },
    {
        "name": "python",
        "prompt": "PythonでFizzBuzzを書いてください。コードのみ出力してください。",
        "json": False,
    },
    {
        "name": "json",
        "prompt": '次のJSONを返してください: {"ok": true, "items": ["a", "b"]}',
        "json": True,
    },
)


def add_llm_parser(sub: argparse._SubParsersAction) -> None:
    llm = sub.add_parser("llm", help="ローカル LLM（Ollama）")
    llm_sub = llm.add_subparsers(dest="llm_command", required=True)

    status = llm_sub.add_parser("status", help="Ollama 接続とメモリ状態")
    status.add_argument("--json", action="store_true")

    models = llm_sub.add_parser("models", help="ローカルモデル一覧")
    models.add_argument("--json", action="store_true")

    show = llm_sub.add_parser("show", help="モデル詳細とライセンス")
    show.add_argument("model")
    show.add_argument("--json", action="store_true")

    chat = llm_sub.add_parser("chat", help="推論を実行する")
    chat.add_argument("prompt")
    chat.add_argument("--model", help="モデル名（既定は設定値）")
    chat.add_argument("--system", help="システムプロンプト")
    chat.add_argument("--json-mode", action="store_true", help="JSON 構造化出力を要求する")
    chat.add_argument("--max-tokens", type=int)
    chat.add_argument("--timeout", type=float)
    chat.add_argument("--json", action="store_true", help="結果を JSON で出力する")

    bench = llm_sub.add_parser("bench", help="モデル別の簡易比較")
    bench.add_argument("--model", action="append", dest="models", help="比較するモデル（複数可）")
    bench.add_argument("--max-tokens", type=int, default=128)
    bench.add_argument("--timeout", type=float, default=120.0)
    bench.add_argument("--json", action="store_true")


def _provider(settings: Settings) -> OllamaProvider:
    return provider_from_settings(settings)


def _model_or_default(args: argparse.Namespace, settings: Settings) -> str:
    return args.model or settings.ollama_model


def _print_model(model: ModelInfo) -> None:
    caps = ",".join(model.capabilities) or "-"
    context = model.context_length or "-"
    print(
        f"{model.name:28} {model.size_bytes / 1_000_000_000:6.2f}GB "
        f"{model.parameter_size:>7} {model.quantization:8} ctx={context} caps={caps}"
    )


def _bench_model(
    provider: OllamaProvider,
    model: str,
    *,
    max_tokens: int,
    timeout: float,
) -> dict:
    results = []
    for case in BENCH_CASES:
        messages = [{"role": "user", "content": case["prompt"]}]
        try:
            result = provider.chat(
                model,
                messages,
                json_mode=case["json"],
                options={"num_predict": max_tokens},
                timeout=timeout,
            )
            content = result.content.strip()
            passed = True
            detail = ""
            if case["name"] == "json":
                try:
                    json.loads(content)
                except json.JSONDecodeError:
                    passed = False
                    detail = "invalid JSON"
            elif case["name"] == "python":
                passed = "def " in content or "print(" in content
                detail = "code-like" if passed else "not code-like"
            elif case["name"] == "japanese":
                passed = bool(content)
                detail = f"{len(content)} chars"
            results.append(
                {
                    "case": case["name"],
                    "passed": passed,
                    "detail": detail,
                    "metrics": result.metrics,
                    "preview": content[:120],
                }
            )
        except LLMError as exc:
            results.append(
                {
                    "case": case["name"],
                    "passed": False,
                    "detail": str(exc),
                    "metrics": {},
                    "preview": "",
                }
            )
    loaded = provider.running_models()
    memory = next((item for item in loaded if item.get("name") == model), None)
    return {
        "model": model,
        "cases": results,
        "loaded": memory,
        "tested_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }


def run_llm(args: argparse.Namespace, settings: Settings) -> int:
    provider = _provider(settings)

    if args.llm_command == "status":
        payload = {
            "health": provider.health(),
            "running_models": provider.running_models(),
            "system_memory": system_memory(),
            "default_model": settings.ollama_model,
        }
        if args.json:
            print(json.dumps(payload, ensure_ascii=False))
        else:
            health = payload["health"]
            print(f"Ollama: {health['base_url']} / version {health.get('version') or '-'}")
            print(f"モデル数: {health['model_count']} / 既定: {settings.ollama_model}")
            memory = payload["system_memory"]
            if memory.get("available"):
                total = memory["total_bytes"] / 1_000_000_000
                free = memory["free_bytes"] / 1_000_000_000
                print(f"メモリ: 合計 {total:.1f}GB / 空き {free:.1f}GB")
            else:
                print("メモリ: 取得できません")
            print("稼働中モデル:")
            if not payload["running_models"]:
                print("  なし")
            for item in payload["running_models"]:
                print(
                    f"  {item['name']} size={item['size_bytes'] / 1_000_000_000:.2f}GB "
                    f"vram={item['size_vram_bytes'] / 1_000_000_000:.2f}GB"
                )
        return 0

    if args.llm_command == "models":
        models = provider.list_models()
        if args.json:
            print(json.dumps([model.to_dict() for model in models], ensure_ascii=False))
        else:
            for model in models:
                _print_model(model)
        return 0

    if args.llm_command == "show":
        data = provider.show_model(args.model)
        if args.json:
            print(json.dumps(data, ensure_ascii=False))
        else:
            print(f"モデル: {data['model']}")
            print(f"Family: {data.get('family')} / Params: {data.get('parameter_size')}")
            print(f"量子化: {data.get('quantization')} / 機能: {', '.join(data.get('capabilities') or [])}")
            license_text = data.get("license") or "-"
            print("ライセンス:")
            for line in license_text.splitlines()[:40]:
                print(f"  {line}")
            if len(license_text.splitlines()) > 40:
                print("  …")
        return 0

    if args.llm_command == "chat":
        messages = []
        if args.system:
            messages.append({"role": "system", "content": args.system})
        messages.append({"role": "user", "content": args.prompt})
        result = provider.chat(
            _model_or_default(args, settings),
            messages,
            json_mode=args.json_mode,
            options={"num_predict": args.max_tokens} if args.max_tokens else None,
            timeout=args.timeout,
        )
        if args.json:
            print(json.dumps(result.to_dict(), ensure_ascii=False))
        else:
            print(result.content)
            metrics = result.metrics
            print(
                f"\n[model={result.model} wall={metrics.get('wall_ms')}ms "
                f"tokens={metrics.get('eval_count')} tok/s={metrics.get('tokens_per_sec')}]"
            )
        return 0

    if args.llm_command == "bench":
        models = args.models or [settings.ollama_model]
        results = [
            _bench_model(provider, model, max_tokens=args.max_tokens, timeout=args.timeout)
            for model in models
        ]
        if args.json:
            print(json.dumps(results, ensure_ascii=False))
        else:
            for result in results:
                print(f"モデル: {result['model']}")
                for case in result["cases"]:
                    mark = "OK" if case["passed"] else "NG"
                    metrics = case["metrics"]
                    print(
                        f"  [{mark}] {case['case']:9} {case['detail']:14} "
                        f"tok/s={metrics.get('tokens_per_sec')} "
                        f"wall={metrics.get('wall_ms')}ms"
                    )
                loaded = result.get("loaded")
                if loaded:
                    print(
                        f"  memory: {loaded['size_bytes'] / 1_000_000_000:.2f}GB "
                        f"(vram {loaded['size_vram_bytes'] / 1_000_000_000:.2f}GB)"
                    )
        return 0

    return 2
