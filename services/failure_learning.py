"""Coding Agent の失敗を分類し、次回実行へ安全な対策だけを適用する。

過去の生のエラー文やタスク内容は再利用せず、分類ごとの固定ガイダンスのみを
プロンプトへ追加する。安全ルール・権限・承認ゲートは変更しない。
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

FAILURE_CATEGORIES = (
    "security_rejected",
    "timeout",
    "context_insufficient",
    "git_error",
    "file_path_error",
    "invalid_code",
    "llm_error",
    "fix_limit",
    "test_failure",
    "repeated_operation",
    "tool_error",
    "max_steps",
    "requirement_unclear",
    "other",
)

GUIDANCE = {
    "security_rejected": (
        "ワークスペース内の通常ファイルだけを扱い、秘密情報・外部パス・任意シェルを"
        "要求しない。拒否された操作を別手段で回避しようとしない。"
    ),
    "timeout": (
        "まず inspect_project / list_files で対象を絞り、大きいファイルは分割して"
        "小さく編集し、早めに run_tests で検証する。"
    ),
    "context_insufficient": (
        "要件を作業単位に分割し、必要なファイルだけを読んで早めにテストする。"
        "入力を短く保ち、長い出力は要約・分割して扱う。"
    ),
    "git_error": (
        "git 操作は読み取り中心にし、git_status / git_diff で状態を確認してから"
        "安全な Tool を使う。commit / push / PR / merge は承認なしに実行しない。"
    ),
    "file_path_error": (
        "編集前に list_files / read_file で存在する相対パスを確認し、"
        "ワークスペース内の正しいパスだけを使う。"
    ),
    "invalid_code": (
        "変更前に構文・型・インポートを確認し、小さく完全なコードを書く。"
        "編集後は必ず run_tests で構文と動作を検証する。"
    ),
    "llm_error": (
        "出力は JSON のみに保ち、Tool 呼び出しは1つずつ小さく行う。"
        "応答が不正なら同じ入力を繰り返さず、簡潔な Tool 呼び出しへ戻す。"
    ),
    "fix_limit": (
        "変更前に既存コードとテストの期待値を読み、失敗原因を特定してから最小の"
        "edit_file を行う。修正後は必ず run_tests を再実行する。"
    ),
    "test_failure": (
        "既存テストと失敗出力を確認し、公開 API を壊さず最小変更で修正する。"
        "編集後は必ず run_tests を再実行し、成功を確認する。"
    ),
    "repeated_operation": (
        "直前と同じ Tool・引数を繰り返さず、結果を読んでから次の操作を変える。"
        "同じ失敗が続く場合は別の Tool や小さな検証手順へ切り替える。"
    ),
    "tool_error": (
        "Tool 名と引数スキーマを確認し、同一 Tool・同一引数の繰り返しを避ける。"
        "失敗した Tool は入力を修正してから再実行する。"
    ),
    "max_steps": (
        "作業を短い手順に分け、必要なファイルだけを読んで早めに実装・テストする。"
        "探索を増やしすぎず、変更と検証を優先する。"
    ),
    "requirement_unclear": (
        "要件の受け入れ条件とテスト対象を先に確認し、不明点を推測で補わない。"
        "実装は小さく検証可能な単位で進める。"
    ),
    "other": "小さく検証可能な単位で進め、変更後は必ずテストで確認する。",
}

SECURITY_MARKERS = (
    "ワークスペース外",
    "秘密情報",
    "許可されていない",
    "拒否",
    "禁止",
    "危険",
    "not allowed",
    "forbidden",
    "outside workspace",
)

SECRET_PATTERNS = (
    re.compile(r"(?i)(api[_-]?key|password|passwd|secret|token)\s*[:=]\s*[\"']?[^\s\"']+"),
    re.compile(r"(?i)bearer\s+[a-z0-9._-]{8,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b"),
)


class FailureLearningError(Exception):
    """失敗学習の入出力エラー。"""


def _utcnow() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "…"


def sanitize_text(text: Any, *, limit: int = 240) -> str:
    value = str(text or "")
    for pattern in SECRET_PATTERNS:
        value = pattern.sub("[REDACTED]", value)
    value = re.sub(r"\s+", " ", value).strip()
    return _clip(value, limit)


def detect_task_type(task: str) -> str:
    text = task.lower()
    if any(
        token in text
        for token in ("webアプリ", "web アプリ", "todoアプリ", "筋トレ管理", "docker compose")
    ):
        return "webapp"
    if any(token in text for token in ("fastapi", "エンドポイント", "endpoint", "api")):
        return "api"
    if any(token in text for token in ("sqlite", "データベース", "database", "crud")):
        return "database"
    if any(token in text for token in ("react", "typescript", "tsx", "コンポーネント", "画面")):
        return "frontend"
    if any(token in text for token in ("pytest", "テスト", "test")):
        return "test"
    if any(token in text for token in ("リファクタ", "refactor", "整理", "共通化")):
        return "refactor"
    if any(token in text for token in ("バグ", "bug", "修正", "fix", "エラー")):
        return "bug_fix"
    return "general"


def _as_dict(result: Any) -> dict:
    if isinstance(result, dict):
        return result
    to_dict = getattr(result, "to_dict", None)
    if callable(to_dict):
        return dict(to_dict())
    return {}


def is_failure(result: Any) -> bool:
    data = _as_dict(result)
    if data.get("status") != "completed":
        return True
    for test in data.get("tests") or []:
        if isinstance(test, dict) and test.get("outcome") in ("failed", "error"):
            return True
    return False


def _tool_output_text(tool_calls: Any) -> str:
    parts = []
    for call in tool_calls or []:
        if not isinstance(call, dict):
            continue
        if call.get("ok", True):
            continue
        output = call.get("output")
        if output:
            parts.append(str(output))
    return " ".join(parts).lower()


def classify_failure(result: Any, *, task: str = "") -> str:
    data = _as_dict(result)
    errors = " ".join(str(error) for error in data.get("errors") or []).lower()
    summary = str(data.get("summary") or "").lower()
    tool_calls = data.get("tool_calls") or []
    tool_errors = [
        str(call.get("error") or "")
        for call in tool_calls
        if isinstance(call, dict) and not call.get("ok", True) and call.get("error")
    ]
    joined_tools = " ".join(tool_errors).lower()
    tool_outputs = _tool_output_text(tool_calls)
    tests = [test for test in data.get("tests") or [] if isinstance(test, dict)]
    failed_tests = any(test.get("outcome") in ("failed", "error") for test in tests)
    combined = f"{errors} {summary} {task}".lower()
    evidence = f"{errors} {joined_tools} {tool_outputs}"

    if any(marker in joined_tools or marker in errors for marker in SECURITY_MARKERS):
        return "security_rejected"
    if any(token in errors for token in ("timeout", "timed out", "タイムアウト")):
        return "timeout"
    if any(
        token in evidence
        for token in (
            "context length",
            "context window",
            "context insufficient",
            "maximum context",
            "too many tokens",
            "token limit",
            "max_tokens",
            "入力が長すぎ",
            "コンテキスト",
            "切り詰め",
            "truncated",
        )
    ):
        return "context_insufficient"
    if any(
        token in evidence
        for token in (
            "not a git repository",
            "git error",
            "git failed",
            "merge conflict",
            "fatal:",
            "git status",
            "git diff",
            "git commit",
            "git push",
            "git pull",
            "git branch",
            "git操作",
        )
    ):
        return "git_error"
    if any(
        token in joined_tools
        for token in (
            "no such file",
            "does not exist",
            "not a directory",
            "ファイルが見つかり",
            "ファイルが存在しません",
            "パス",
            "path",
            "ディレクトリ",
            "directory",
        )
    ):
        return "file_path_error"
    if any(
        token in evidence
        for token in (
            "syntaxerror",
            "indentationerror",
            "invalid syntax",
            "nameerror",
            "unboundlocalerror",
            "jsondecodeerror",
            "could not parse",
            "不正なコード",
            "構文エラー",
            "コンパイルエラー",
        )
    ):
        return "invalid_code"
    if errors.startswith("llm:") or "llm:" in errors or "接続できません" in errors:
        return "llm_error"
    if "修正回数が上限" in errors or "fix limit" in errors or "maximum fixes" in errors:
        return "fix_limit"
    if failed_tests or "テストが失敗" in errors or "テストを実行できません" in errors:
        return "test_failure"
    if int(data.get("duplicate_calls") or 0) > 0 or "同一 tool" in joined_tools or "同一ツール" in joined_tools:
        return "repeated_operation"
    if tool_errors:
        return "tool_error"
    if "最大ステップ" in errors or "max steps" in errors:
        return "max_steps"
    if "要件" in combined and any(token in combined for token in ("不明", "曖昧", "確認")):
        return "requirement_unclear"
    return "other"


def _fingerprint(task: str) -> str:
    normalized = re.sub(r"\s+", " ", task.strip().lower())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def record_failure(
    learning_file: Path,
    *,
    task: str,
    model: str,
    result: Any,
    task_type: str | None = None,
    category: str | None = None,
) -> dict | None:
    if not is_failure(result):
        return None
    data = _as_dict(result)
    resolved_category = category or classify_failure(data, task=task)
    if resolved_category not in FAILURE_CATEGORIES:
        resolved_category = "other"
    tool_errors = []
    for call in data.get("tool_calls") or []:
        if not isinstance(call, dict) or call.get("ok", True):
            continue
        error = sanitize_text(call.get("error"), limit=200)
        if error and error not in tool_errors:
            tool_errors.append(error)
    errors = [
        sanitize_text(error, limit=200)
        for error in (data.get("errors") or [])[:3]
        if str(error).strip()
    ]
    record = {
        "timestamp": _utcnow(),
        "trace_id": sanitize_text(data.get("trace_id") or "", limit=64),
        "task_type": task_type or detect_task_type(task),
        "category": resolved_category,
        "model": sanitize_text(model, limit=120),
        "task_fingerprint": _fingerprint(task),
        "task_summary": sanitize_text(task, limit=200),
        "status": str(data.get("status") or "unknown"),
        "steps": int(data.get("steps") or 0),
        "fixes": int(data.get("fixes") or 0),
        "duplicate_calls": int(data.get("duplicate_calls") or 0),
        "errors": errors,
        "tool_errors": tool_errors[:3],
    }
    try:
        learning_file.parent.mkdir(parents=True, exist_ok=True)
        with learning_file.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as exc:
        raise FailureLearningError(f"失敗ログを書き込めません: {exc}") from exc
    return record


def load_failure_records(
    learning_file: Path, *, limit: int = 500
) -> list[dict]:
    if limit < 1:
        return []
    if not learning_file.exists():
        return []
    try:
        lines = learning_file.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise FailureLearningError(f"失敗ログを読み込めません: {exc}") from exc
    records: list[dict] = []
    for line in lines[-limit:]:
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(item, dict):
            continue
        category = item.get("category")
        if category not in FAILURE_CATEGORIES:
            continue
        records.append(
            {
                "timestamp": str(item.get("timestamp") or ""),
                "trace_id": sanitize_text(item.get("trace_id") or "", limit=64),
                "task_type": sanitize_text(item.get("task_type") or "general", limit=40),
                "category": category,
                "model": sanitize_text(item.get("model") or "", limit=120),
                "task_fingerprint": str(item.get("task_fingerprint") or ""),
                "task_summary": sanitize_text(item.get("task_summary") or "", limit=200),
                "status": sanitize_text(item.get("status") or "", limit=40),
                "steps": int(item.get("steps") or 0),
                "fixes": int(item.get("fixes") or 0),
                "duplicate_calls": int(item.get("duplicate_calls") or 0),
                "errors": [
                    sanitize_text(error, limit=200)
                    for error in (item.get("errors") or [])[:3]
                ],
                "tool_errors": [
                    sanitize_text(error, limit=200)
                    for error in (item.get("tool_errors") or [])[:3]
                ],
            }
        )
    return records


def summarize_failures(records: list[dict]) -> dict:
    by_category: dict[str, int] = {}
    by_task_type: dict[str, int] = {}
    for record in records:
        category = str(record.get("category") or "other")
        task_type = str(record.get("task_type") or "general")
        by_category[category] = by_category.get(category, 0) + 1
        by_task_type[task_type] = by_task_type.get(task_type, 0) + 1
    return {
        "total": len(records),
        "by_category": dict(sorted(by_category.items(), key=lambda item: (-item[1], item[0]))),
        "by_task_type": dict(
            sorted(by_task_type.items(), key=lambda item: (-item[1], item[0]))
        ),
        "categories": list(FAILURE_CATEGORIES),
    }


def build_failure_guidance(
    learning_file: Path,
    *,
    task: str,
    limit: int = 500,
) -> dict:
    task_type = detect_task_type(task)
    try:
        records = load_failure_records(learning_file, limit=limit)
    except FailureLearningError:
        records = []
    matches = [record for record in records if record.get("task_type") == task_type]
    counts: dict[str, int] = {}
    recency: dict[str, int] = {}
    for index, record in enumerate(matches):
        category = str(record.get("category") or "other")
        counts[category] = counts.get(category, 0) + 1
        recency[category] = max(recency.get(category, -1), index)
    ranked = sorted(
        counts,
        key=lambda category: (-counts[category], -recency.get(category, -1)),
    )[:2]
    categories = [
        {
            "category": category,
            "count": counts[category],
            "guidance": GUIDANCE.get(category, GUIDANCE["other"]),
        }
        for category in ranked
    ]
    if not categories:
        return {
            "applied": False,
            "task_type": task_type,
            "categories": [],
            "prompt": "",
            "records_considered": 0,
            "safety": {"weakens_rules": False, "raw_content_excluded": True},
        }
    lines = [
        f"- {item['category']}（過去{_format_count(item['count'])}回）: {item['guidance']}"
        for item in categories
    ]
    prompt = (
        "過去の同種タスクの失敗傾向に対する安全な対策です。"
        "安全ルール・権限・承認ゲートは変更せず、必ず守ってください。\n"
        + "\n".join(lines)
    )
    return {
        "applied": True,
        "task_type": task_type,
        "categories": categories,
        "prompt": prompt,
        "records_considered": len(matches),
        "safety": {"weakens_rules": False, "raw_content_excluded": True},
    }


def _format_count(count: int) -> str:
    return str(count)
