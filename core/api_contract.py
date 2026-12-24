"""Python公開APIと既存テストの互換性を決定的に比較する。

Coding Agent の実装前後で公開関数・クラス・メソッドのシグネチャと戻り値注釈を比較し、
削除・変更を互換性違反として記録する。既存テストはハッシュで保護し、無断変更を検出する。
LLM・外部通信・書き込みは行わない。
"""

from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path

SKIP_PARTS = {
    ".git",
    ".venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
}
EXCLUDED_PYTHON_FILES = {"benchmark_hidden_test.py"}
PRESERVATION_KEYWORDS = (
    "リファクタ",
    "refactor",
    "公開関数",
    "公開api",
    "public api",
    "互換",
    "挙動を維持",
    "既存の関数",
    "既存api",
)


def is_test_file(relative: str | Path) -> bool:
    path = Path(relative)
    name = path.name
    if name.startswith("test_") or name.endswith("_test.py"):
        return True
    return "tests" in path.parts


def task_requires_api_preservation(task: str) -> bool:
    lowered = task.lower()
    return any(keyword in lowered for keyword in PRESERVATION_KEYWORDS)


def _iter_python_files(workspace: Path) -> list[Path]:
    workspace = workspace.resolve()
    result: list[Path] = []
    for path in sorted(workspace.rglob("*.py")):
        if not path.is_file():
            continue
        try:
            relative = path.relative_to(workspace)
        except ValueError:
            continue
        if any(part in SKIP_PARTS for part in relative.parts):
            continue
        if relative.as_posix() in EXCLUDED_PYTHON_FILES:
            continue
        if is_test_file(relative):
            continue
        result.append(relative)
    return result


def _function_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    prefix = "async " if isinstance(node, ast.AsyncFunctionDef) else ""
    arguments = ast.unparse(node.args)
    returns = ast.unparse(node.returns) if node.returns is not None else "Any"
    return f"{prefix}({arguments}) -> {returns}"


def _raised_exception_types(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    class Visitor(ast.NodeVisitor):
        def __init__(self) -> None:
            self.types: set[str] = set()

        def visit_FunctionDef(self, child: ast.FunctionDef) -> None:
            return

        def visit_AsyncFunctionDef(self, child: ast.AsyncFunctionDef) -> None:
            return

        def visit_ClassDef(self, child: ast.ClassDef) -> None:
            return

        def visit_Lambda(self, child: ast.Lambda) -> None:
            return

        def visit_Raise(self, child: ast.Raise) -> None:
            if child.exc is None:
                self.types.add("reraise")
                return
            if isinstance(child.exc, ast.Call):
                name = ast.unparse(child.exc.func)
            else:
                name = ast.unparse(child.exc)
            if name:
                self.types.add(name)

    visitor = Visitor()
    for statement in node.body:
        visitor.visit(statement)
    return sorted(visitor.types)


def _public_symbols(path: Path) -> dict:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    symbols: dict[str, dict] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("_"):
                continue
            symbols[node.name] = {
                "kind": "async_function" if isinstance(node, ast.AsyncFunctionDef) else "function",
                "signature": _function_signature(node),
                "raises": _raised_exception_types(node),
            }
        elif isinstance(node, ast.ClassDef):
            if node.name.startswith("_"):
                continue
            symbols[node.name] = {
                "kind": "class",
                "bases": [ast.unparse(base) for base in node.bases],
            }
            for item in node.body:
                if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                if item.name.startswith("_") and item.name != "__init__":
                    continue
                symbols[f"{node.name}.{item.name}"] = {
                    "kind": "method",
                    "signature": _function_signature(item),
                    "raises": _raised_exception_types(item),
                }
    return symbols


def snapshot_public_api(workspace: Path) -> dict[str, dict]:
    workspace = workspace.resolve()
    snapshot: dict[str, dict] = {}
    for relative in _iter_python_files(workspace):
        try:
            snapshot[relative.as_posix()] = _public_symbols(workspace / relative)
        except (OSError, SyntaxError, UnicodeDecodeError, ValueError) as exc:
            snapshot[relative.as_posix()] = {
                "<parse_error>": {"kind": "parse_error", "message": type(exc).__name__}
            }
    return snapshot


def _digest(value: object) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def compare_public_api(before: dict[str, dict], after: dict[str, dict]) -> dict:
    breaking: list[dict] = []
    added: list[dict] = []
    compared_files: list[str] = []
    for relative in sorted(set(before) | set(after)):
        before_symbols = before.get(relative)
        after_symbols = after.get(relative)
        if before_symbols is None:
            added.append({"path": relative, "symbol": "<module>", "kind": "added_file"})
            continue
        if after_symbols is None:
            breaking.append(
                {
                    "path": relative,
                    "symbol": "<module>",
                    "kind": "removed_file",
                    "before": before_symbols,
                }
            )
            continue
        compared_files.append(relative)
        for symbol in sorted(set(before_symbols) | set(after_symbols)):
            if symbol not in after_symbols:
                breaking.append(
                    {
                        "path": relative,
                        "symbol": symbol,
                        "kind": "removed_symbol",
                        "before": before_symbols[symbol],
                    }
                )
            elif symbol not in before_symbols:
                added.append(
                    {
                        "path": relative,
                        "symbol": symbol,
                        "kind": "added_symbol",
                        "after": after_symbols[symbol],
                    }
                )
            elif before_symbols[symbol] != after_symbols[symbol]:
                breaking.append(
                    {
                        "path": relative,
                        "symbol": symbol,
                        "kind": "changed_symbol",
                        "before": before_symbols[symbol],
                        "after": after_symbols[symbol],
                    }
                )
    return {
        "compatible": not breaking,
        "breaking_changes": breaking,
        "added_symbols": added,
        "compared_files": compared_files,
        "before_digest": _digest(before),
        "after_digest": _digest(after),
    }


def snapshot_test_files(workspace: Path) -> dict[str, str]:
    workspace = workspace.resolve()
    snapshot: dict[str, str] = {}
    for path in sorted(workspace.rglob("*")):
        if not path.is_file():
            continue
        try:
            relative = path.relative_to(workspace)
        except ValueError:
            continue
        if any(part in SKIP_PARTS for part in relative.parts):
            continue
        if relative.as_posix() in EXCLUDED_PYTHON_FILES:
            continue
        if not is_test_file(relative):
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        snapshot[relative.as_posix()] = digest
    return snapshot


def compare_test_files(before: dict[str, str], after: dict[str, str]) -> dict:
    modified = sorted(path for path in before if path in after and before[path] != after[path])
    removed = sorted(path for path in before if path not in after)
    added = sorted(path for path in after if path not in before)
    return {
        "unchanged": not modified and not removed,
        "modified": modified,
        "removed": removed,
        "added": added,
        "checked_existing_tests": len(before),
    }
