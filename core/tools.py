"""安全なツール実行基盤。

Coding Agent に公開するツールを、ワークスペース制限・権限・タイムアウト・
実行ログ付きで提供する。任意のシェルコマンドは許可しない。
"""

from __future__ import annotations

import hashlib
import json
import shlex
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

MAX_FILE_BYTES = 256_000
MAX_LIST_ENTRIES = 400
MAX_TOOL_OUTPUT = 20_000
FORBIDDEN_PARTS = {".git", ".venv", "node_modules", "__pycache__"}
SECRET_NAMES = {".env", ".env.local", "id_rsa", "id_ed25519", "credentials.json"}
ALLOWED_TEST_PREFIXES = (
    ("python", "-m", "pytest"),
    ("python3", "-m", "pytest"),
    ("pytest",),
    ("npm", "test"),
    ("npm", "run", "test"),
    ("npx", "vitest", "run"),
    ("docker", "compose", "config"),
)


class ToolError(Exception):
    """ツール実行の検証失敗。"""

    def __init__(self, message: str, *, code: str = "tool_error") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict
    permission: str
    timeout_sec: int
    handler: Callable[[ToolContext, dict], object]


@dataclass
class ToolContext:
    workspace: Path
    allow_write: bool = True
    allow_test: bool = True
    log_file: Path | None = None
    trace_id: str = ""
    python_executable: str | None = None


@dataclass
class ToolResult:
    name: str
    ok: bool
    output: object = None
    error: str | None = None
    error_code: str | None = None
    duration_ms: int = 0

    def to_dict(self) -> dict:
        return {
            "tool": self.name,
            "ok": self.ok,
            "output": self.output,
            "error": self.error,
            "error_code": self.error_code,
            "duration_ms": self.duration_ms,
        }


def _utcnow() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _safe_path(workspace: Path, raw: str) -> Path:
    if not isinstance(raw, str) or not raw.strip():
        raise ToolError("path が空です", code="invalid_path")
    if "\x00" in raw or raw.startswith(("/", "~")):
        raise ToolError(
            "絶対パスは指定できません。相対パス（例: app.py、.）で指定してください",
            code="absolute_path_forbidden",
        )
    candidate = (workspace / raw).resolve()
    workspace = workspace.resolve()
    if candidate != workspace and workspace not in candidate.parents:
        raise ToolError(
            "ワークスペース外のパスは指定できません", code="outside_workspace"
        )
    if any(part in FORBIDDEN_PARTS for part in candidate.relative_to(workspace).parts):
        raise ToolError("保護されたパスです", code="protected_path")
    if candidate.name in SECRET_NAMES or candidate.suffix in (".pem", ".key"):
        raise ToolError(
            "秘密情報らしきファイルは扱えません", code="secret_file_forbidden"
        )
    return candidate


def _validate_arguments(schema: dict, arguments: dict) -> None:
    if not isinstance(arguments, dict):
        raise ToolError(
            "arguments はオブジェクトで指定してください", code="invalid_arguments"
        )
    if schema.get("type") not in (None, "object"):
        raise ToolError("Tool スキーマが不正です", code="invalid_schema")
    try:
        serialized_size = len(
            json.dumps(arguments, ensure_ascii=False, default=str).encode("utf-8")
        )
    except (TypeError, ValueError) as exc:
        raise ToolError(
            "arguments を JSON として解釈できません", code="invalid_arguments"
        ) from exc
    if serialized_size > 1_000_000:
        raise ToolError("arguments が大きすぎます", code="argument_too_long")
    properties = schema.get("properties") or {}
    for name in schema.get("required") or []:
        if name not in arguments:
            raise ToolError(f"{name} は必須です", code="missing_argument")
    for name, value in arguments.items():
        if name not in properties:
            raise ToolError(
                f"未定義の引数です: {name}", code="unknown_argument"
            )
        spec = properties[name] or {}
        expected = spec.get("type")
        if expected == "string" and not isinstance(value, str):
            raise ToolError(
                f"{name} は文字列で指定してください", code="invalid_argument_type"
            )
        if expected == "integer":
            if not isinstance(value, int) or isinstance(value, bool):
                raise ToolError(
                    f"{name} は整数で指定してください", code="invalid_argument_type"
                )
            minimum = spec.get("minimum")
            maximum = spec.get("maximum")
            if minimum is not None and value < minimum:
                raise ToolError(
                    f"{name} は {minimum} 以上です",
                    code="invalid_argument_range",
                )
            if maximum is not None and value > maximum:
                raise ToolError(
                    f"{name} は {maximum} 以下です",
                    code="invalid_argument_range",
                )
        if expected == "number" and (
            not isinstance(value, (int, float)) or isinstance(value, bool)
        ):
            raise ToolError(
                f"{name} は数値で指定してください", code="invalid_argument_type"
            )
        if expected == "boolean" and not isinstance(value, bool):
            raise ToolError(
                f"{name} は真偽値で指定してください", code="invalid_argument_type"
            )
        if expected == "array" and (
            not isinstance(value, list) or not all(isinstance(item, str) for item in value)
        ):
            raise ToolError(
                f"{name} は文字列のリストで指定してください",
                code="invalid_argument_type",
            )
        enum = spec.get("enum")
        if enum is not None and value not in enum:
            raise ToolError(
                f"{name} は {', '.join(enum)} のいずれかです",
                code="invalid_argument_enum",
            )
        max_length = spec.get("maxLength")
        if max_length is not None and isinstance(value, str) and len(value) > max_length:
            raise ToolError(
                f"{name} は {max_length} 文字以内です",
                code="argument_too_long",
            )


def _read_text(path: Path, *, max_bytes: int = MAX_FILE_BYTES) -> str:
    if not path.exists():
        raise ToolError(f"ファイルが見つかりません: {path.name}")
    if not path.is_file():
        raise ToolError(f"ファイルではありません: {path.name}")
    size = path.stat().st_size
    if size > max_bytes:
        raise ToolError(f"ファイルが大きすぎます: {size} bytes")
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ToolError("UTF-8 のテキストファイルではありません") from exc
    if "\x00" in text:
        raise ToolError("バイナリファイルは読み取れません")
    return text


def _run_checked(command: list[str], *, cwd: Path, timeout: int) -> dict:
    try:
        completed = subprocess.run(
            command,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise ToolError(f"コマンドが見つかりません: {command[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ToolError(f"コマンドがタイムアウトしました: {' '.join(command)}") from exc
    output = ((completed.stdout or "") + (completed.stderr or "")).strip()
    return {
        "command": command,
        "returncode": completed.returncode,
        "output": output[:MAX_TOOL_OUTPUT],
        "truncated": len(output) > MAX_TOOL_OUTPUT,
    }


def detect_test_command(workspace: Path) -> list[str] | None:
    if (workspace / "pyproject.toml").exists() or (workspace / "pytest.ini").exists():
        return [sys.executable, "-m", "pytest", "-q"]
    if (workspace / "tests").is_dir():
        return [sys.executable, "-m", "pytest", "-q"]
    if any(workspace.glob("test_*.py")) or any(workspace.glob("*_test.py")):
        return [sys.executable, "-m", "pytest", "-q"]
    package = workspace / "package.json"
    if package.exists():
        try:
            data = json.loads(package.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            data = {}
        scripts = data.get("scripts") if isinstance(data, dict) else {}
        if isinstance(scripts, dict) and "test" in scripts:
            return ["npm", "test", "--", "--run"]
    if (workspace / "compose.yaml").exists() or (workspace / "docker-compose.yml").exists():
        return ["docker", "compose", "config", "--quiet"]
    return None


def _allowed_test_command(command: list[str]) -> bool:
    return any(tuple(command[: len(prefix)]) == prefix for prefix in ALLOWED_TEST_PREFIXES)


def _summary(value: object) -> object:
    if isinstance(value, str):
        return value[:MAX_TOOL_OUTPUT]
    if isinstance(value, list):
        return value[:200]
    if isinstance(value, dict):
        return {key: _summary(item) for key, item in list(value.items())[:50]}
    return value


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._tools:
            raise ValueError(f"ツールが重複しています: {spec.name}")
        if spec.permission not in ("read", "write", "execute"):
            raise ValueError(f"不正な権限です: {spec.permission}")
        schema = spec.input_schema
        if not isinstance(schema, dict) or schema.get("type") != "object":
            raise ValueError(f"Tool スキーマは object 型である必要があります: {spec.name}")
        properties = schema.get("properties")
        if not isinstance(properties, dict):
            raise ValueError(f"Tool スキーマの properties が不正です: {spec.name}")
        required = schema.get("required", [])
        if not isinstance(required, list) or any(
            not isinstance(name, str) or name not in properties for name in required
        ):
            raise ValueError(f"Tool スキーマの required が不正です: {spec.name}")
        self._tools[spec.name] = spec

    def names(self) -> list[str]:
        return sorted(self._tools)

    def definitions(self) -> list[dict]:
        return [
            {
                "type": "function",
                "function": {
                    "name": spec.name,
                    "description": spec.description,
                    "parameters": spec.input_schema,
                },
            }
            for _, spec in sorted(self._tools.items())
        ]

    def execute(self, name: str, arguments: dict, context: ToolContext) -> ToolResult:
        spec = self._tools.get(name)
        started = time.perf_counter()
        if spec is None:
            result = ToolResult(
                str(name),
                False,
                error=f"未登録のツールです: {name}",
                error_code="unknown_tool",
            )
            result.duration_ms = int((time.perf_counter() - started) * 1000)
            _log_tool(context, str(name), "unknown", arguments, result, registered=False)
            return result
        try:
            _validate_arguments(spec.input_schema, arguments)
            if spec.permission == "write" and not context.allow_write:
                raise ToolError("書き込みは許可されていません", code="permission_denied")
            if spec.permission == "execute" and not context.allow_test:
                raise ToolError("コマンド実行は許可されていません", code="permission_denied")
            output = spec.handler(context, arguments)
            result = ToolResult(name, True, output=output)
        except ToolError as exc:
            result = ToolResult(name, False, error=str(exc), error_code=exc.code)
        except Exception as exc:
            result = ToolResult(
                name,
                False,
                error=f"{type(exc).__name__}: {exc}",
                error_code="internal_error",
            )
        result.duration_ms = int((time.perf_counter() - started) * 1000)
        _log_tool(context, name, spec.permission, arguments, result, registered=True)
        return result


def _log_tool(
    context: ToolContext,
    name: str,
    permission: str,
    arguments: object,
    result: ToolResult,
    *,
    registered: bool,
) -> None:
    if context.log_file is None:
        return
    try:
        payload = json.dumps(
            arguments, ensure_ascii=False, sort_keys=True, default=str
        )
    except (TypeError, ValueError):
        payload = repr(arguments)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
    entry = {
        "timestamp": _utcnow(),
        "trace_id": context.trace_id,
        "tool": name,
        "registered": registered,
        "permission": permission,
        "args_hash": digest,
        "args": _safe_args(arguments),
        "ok": result.ok,
        "error": result.error,
        "error_code": result.error_code,
        "duration_ms": result.duration_ms,
    }
    try:
        context.log_file.parent.mkdir(parents=True, exist_ok=True)
        with context.log_file.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        return


def _safe_args(arguments: object) -> dict:
    if not isinstance(arguments, dict):
        return {"invalid_arguments_type": type(arguments).__name__}
    safe = {}
    for key, value in arguments.items():
        if key in ("content", "old", "new"):
            safe[key] = f"<{len(str(value))} chars>"
        else:
            safe[key] = _summary(value)
    return safe


def _tool_list_skills(context: ToolContext, arguments: dict) -> list[dict]:
    from skills.registry import build_registry

    return [spec.to_dict() for spec in build_registry().specs()]


def _tool_read_file(context: ToolContext, arguments: dict) -> dict:
    path = _safe_path(context.workspace, arguments["path"])
    text = _read_text(path)
    return {"path": str(path.relative_to(context.workspace)), "content": text}


def _tool_write_file(context: ToolContext, arguments: dict) -> dict:
    path = _safe_path(context.workspace, arguments["path"])
    content = arguments["content"]
    if len(content.encode("utf-8")) > MAX_FILE_BYTES:
        raise ToolError("書き込む内容が大きすぎます")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return {
        "path": str(path.relative_to(context.workspace)),
        "bytes": len(content.encode("utf-8")),
    }


def _tool_edit_file(context: ToolContext, arguments: dict) -> dict:
    path = _safe_path(context.workspace, arguments["path"])
    text = _read_text(path)
    old = arguments["old"]
    new = arguments["new"]
    if old not in text:
        raise ToolError("old 文字列がファイル内に見つかりません")
    if text.count(old) > 1:
        raise ToolError("old 文字列が複数箇所にあります。より長い文脈を指定してください")
    updated = text.replace(old, new, 1)
    if len(updated.encode("utf-8")) > MAX_FILE_BYTES:
        raise ToolError("編集後のファイルが大きすぎます")
    path.write_text(updated, encoding="utf-8")
    return {"path": str(path.relative_to(context.workspace)), "bytes": len(updated.encode("utf-8"))}


def _tool_list_files(context: ToolContext, arguments: dict) -> dict:
    base = _safe_path(context.workspace, arguments.get("path", "."))
    recursive = bool(arguments.get("recursive", False))
    entries: list[str] = []
    if base.is_file():
        entries.append(str(base.relative_to(context.workspace)))
    elif base.is_dir():
        iterator = base.rglob("*") if recursive else base.iterdir()
        for item in iterator:
            if any(part in FORBIDDEN_PARTS for part in item.relative_to(context.workspace).parts):
                continue
            if item.is_file():
                entries.append(str(item.relative_to(context.workspace)))
            if len(entries) >= MAX_LIST_ENTRIES:
                break
    return {"path": str(base.relative_to(context.workspace)) or ".", "files": sorted(entries)}


def _clear_pycache(workspace: Path) -> None:
    for cache in workspace.rglob("__pycache__"):
        if "node_modules" in cache.parts:
            continue
        shutil.rmtree(cache, ignore_errors=True)


def _tool_run_tests(context: ToolContext, arguments: dict) -> dict:
    _clear_pycache(context.workspace)
    raw = arguments.get("command")
    if raw:
        try:
            command = shlex.split(raw)
        except ValueError as exc:
            raise ToolError("command を解析できません") from exc
        if not _allowed_test_command(command):
            raise ToolError(
                "許可されていないテストコマンドです。"
                "pytest -q や python -m pytest -q など許可された形式で指定してください"
            )
    else:
        command = detect_test_command(context.workspace)
        if command is None:
            raise ToolError("テストコマンドを検出できません")
    if context.python_executable:
        python = context.python_executable
        if command[0] == "pytest":
            command = [python, "-m", "pytest", *command[1:]]
        elif command[0] in ("python", "python3", sys.executable):
            command = [python, *command[1:]]
    timeout = arguments.get("timeout", 120)
    if not isinstance(timeout, int) or not 1 <= timeout <= 300:
        raise ToolError("timeout は 1〜300 秒です", code="invalid_argument_range")
    return _run_checked(command, cwd=context.workspace, timeout=timeout)


def _tool_inspect_project(context: ToolContext, arguments: dict) -> dict:
    workspace = context.workspace
    top = sorted(
        item.name
        for item in workspace.iterdir()
        if item.name not in FORBIDDEN_PARTS
    ) if workspace.exists() else []
    package_scripts: list[str] = []
    package = workspace / "package.json"
    if package.exists():
        try:
            data = json.loads(package.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("scripts"), dict):
                package_scripts = sorted(data["scripts"])
        except (ValueError, OSError):
            pass
    return {
        "workspace": str(workspace),
        "top_level": top,
        "has_pyproject": (workspace / "pyproject.toml").exists(),
        "has_package_json": package.exists(),
        "package_scripts": package_scripts,
        "has_compose": (workspace / "compose.yaml").exists()
        or (workspace / "docker-compose.yml").exists(),
        "test_command": detect_test_command(workspace),
    }


def _tool_git_status(context: ToolContext, arguments: dict) -> dict:
    return _run_checked(["git", "status", "--porcelain"], cwd=context.workspace, timeout=30)


def _tool_git_diff(context: ToolContext, arguments: dict) -> dict:
    command = ["git", "diff"]
    if arguments.get("staged"):
        command.append("--cached")
    path = arguments.get("path")
    if path:
        command.extend(["--", path])
    return _run_checked(command, cwd=context.workspace, timeout=30)


STRING = {"type": "string"}


def build_tool_registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            "list_skills",
            "RyotaOS に登録されている Skill の仕様を一覧する",
            {"type": "object", "properties": {}, "required": []},
            "read",
            10,
            _tool_list_skills,
        )
    )
    registry.register(
        ToolSpec(
            "read_file",
            "ワークスペース内のテキストファイルを読む",
            {
                "type": "object",
                "properties": {"path": {**STRING, "maxLength": 400}},
                "required": ["path"],
            },
            "read",
            10,
            _tool_read_file,
        )
    )
    registry.register(
        ToolSpec(
            "write_file",
            "ワークスペース内にテキストファイルを作成・上書きする",
            {
                "type": "object",
                "properties": {
                    "path": {**STRING, "maxLength": 400},
                    "content": {**STRING, "maxLength": MAX_FILE_BYTES},
                },
                "required": ["path", "content"],
            },
            "write",
            10,
            _tool_write_file,
        )
    )
    registry.register(
        ToolSpec(
            "edit_file",
            "ワークスペース内のファイルの一意な文字列を置換する",
            {
                "type": "object",
                "properties": {
                    "path": {**STRING, "maxLength": 400},
                    "old": {**STRING, "maxLength": MAX_FILE_BYTES},
                    "new": {**STRING, "maxLength": MAX_FILE_BYTES},
                },
                "required": ["path", "old", "new"],
            },
            "write",
            10,
            _tool_edit_file,
        )
    )
    registry.register(
        ToolSpec(
            "list_files",
            "ワークスペース内のファイル一覧を返す",
            {
                "type": "object",
                "properties": {
                    "path": {**STRING, "maxLength": 400},
                    "recursive": {"type": "boolean"},
                },
            },
            "read",
            10,
            _tool_list_files,
        )
    )
    registry.register(
        ToolSpec(
            "run_tests",
            "許可されたテストコマンドを実行する（pytest / npm test / docker compose config）",
            {
                "type": "object",
                "properties": {
                    "command": {**STRING, "maxLength": 300},
                    "timeout": {"type": "integer", "minimum": 1, "maximum": 300},
                },
            },
            "execute",
            180,
            _tool_run_tests,
        )
    )
    registry.register(
        ToolSpec(
            "inspect_project",
            "プロジェクト構成とテストコマンドを読み取る",
            {"type": "object", "properties": {}, "required": []},
            "read",
            10,
            _tool_inspect_project,
        )
    )
    registry.register(
        ToolSpec(
            "git_status",
            "git status --porcelain を読み取る",
            {"type": "object", "properties": {}, "required": []},
            "read",
            30,
            _tool_git_status,
        )
    )
    registry.register(
        ToolSpec(
            "git_diff",
            "git diff を読み取る",
            {
                "type": "object",
                "properties": {
                    "staged": {"type": "boolean"},
                    "path": {**STRING, "maxLength": 400},
                },
            },
            "read",
            30,
            _tool_git_diff,
        )
    )
    return registry
