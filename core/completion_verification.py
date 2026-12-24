"""完了条件を LLM の自己申告から独立して検証する。

ワークスペース差分・必須ファイル・テスト結果・公開 API 互換性・既存テスト不変性・
公開受け入れ条件を決定的に確認し、未達なら完了を拒否する。秘密情報やファイル内容は
結果へ含めない。
"""

from __future__ import annotations

import ast
import hashlib
import re
from pathlib import Path

SKIP_PARTS = {
    ".git",
    ".venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
}
EXCLUDED_FILES = {"benchmark_hidden_test.py"}
SECRET_SUFFIXES = (".pem", ".key")
SECRET_NAMES = {".env", ".env.local", "id_rsa", "id_ed25519", "credentials.json"}
FILE_PATTERN = re.compile(
    r"(?<![\w/.-])((?:[\w.-]+/)*[\w.-]+\.(?:py|pyi|tsx?|jsx?|json|md|ya?ml|toml|ini|cfg|txt|html|css|sql|sh))"
    r"(?=$|[\s、。，,;:）)\]」』\"'])",
    re.IGNORECASE,
)
READ_ONLY_PATTERNS = (
    "調査のみ",
    "調査だけ",
    "分析のみ",
    "分析だけ",
    "説明のみ",
    "説明だけ",
    "報告のみ",
    "read-only",
    "readonly",
    "変更せずに",
    "ファイルを変更しない",
    "コードを変更しない",
    "実装を変更しない",
)
MUTATION_KEYWORDS = (
    "修正",
    "直し",
    "直す",
    "バグ",
    "実装",
    "追加",
    "作成",
    "作る",
    "抽出",
    "リファクタ",
    "refactor",
    "fix",
    "implement",
    "add",
    "create",
    "update",
    "delete",
    "rename",
    "change",
    "変換",
    "定義",
)
TEST_ONLY_PATTERNS = (
    "テストを通",
    "テストが通",
    "pytest を成功",
    "pytestを通",
    "pytest が成功",
    "make tests pass",
)
PYTHON_FUNCTION_PATTERN = re.compile(r"\b([a-z_][a-zA-Z0-9_]*)\s*\(")
COMMON_CALL_NAMES = {
    "print",
    "len",
    "path",
    "open",
    "str",
    "int",
    "float",
    "bool",
    "list",
    "dict",
    "set",
    "tuple",
    "range",
    "isinstance",
    "pytest",
    "assert",
}


def _is_secret_file(relative: Path) -> bool:
    return relative.name in SECRET_NAMES or relative.suffix in SECRET_SUFFIXES


def _digest(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()[:24]


def snapshot_workspace_files(workspace: Path) -> dict[str, str]:
    workspace = workspace.resolve()
    snapshot: dict[str, str] = {}
    if not workspace.exists():
        return snapshot
    for path in sorted(workspace.rglob("*")):
        if not path.is_file():
            continue
        try:
            relative = path.relative_to(workspace)
        except ValueError:
            continue
        if any(part in SKIP_PARTS for part in relative.parts):
            continue
        if relative.as_posix() in EXCLUDED_FILES or _is_secret_file(relative):
            continue
        try:
            snapshot[relative.as_posix()] = _digest(path)
        except OSError:
            continue
    return snapshot


def compare_workspace_files(before: dict[str, str], after: dict[str, str]) -> dict:
    added = sorted(path for path in after if path not in before)
    modified = sorted(
        path for path in before if path in after and before[path] != after[path]
    )
    removed = sorted(path for path in before if path not in after)
    return {
        "changed": bool(added or modified or removed),
        "added": added,
        "modified": modified,
        "removed": removed,
    }


def _all_text(task: str, acceptance_criteria: list[str] | None) -> str:
    return "\n".join([task, *(acceptance_criteria or [])])


def task_requires_changes(
    task: str,
    *,
    acceptance_criteria: list[str] | None = None,
    tests_passed: bool | None = None,
) -> bool:
    text = _all_text(task, acceptance_criteria)
    lowered = text.lower()
    if any(pattern in lowered for pattern in READ_ONLY_PATTERNS):
        return False
    if any(keyword in lowered for keyword in MUTATION_KEYWORDS):
        return True
    if any(pattern in lowered for pattern in TEST_ONLY_PATTERNS):
        return not bool(tests_passed)
    return True


def task_requires_tests(
    task: str,
    *,
    acceptance_criteria: list[str] | None = None,
    test_command_detected: bool,
    has_test_results: bool,
) -> bool:
    if test_command_detected or has_test_results:
        return True
    text = _all_text(task, acceptance_criteria).lower()
    return any(
        token in text
        for token in ("pytest", "テスト", "test", "run_tests", "npm test")
    )


def extract_required_files(
    task: str, acceptance_criteria: list[str] | None = None
) -> list[str]:
    text = _all_text(task, acceptance_criteria)
    found: list[str] = []
    for match in FILE_PATTERN.finditer(text):
        candidate = match.group(1).strip("./")
        if candidate and candidate not in found:
            found.append(candidate)
    if "readme" in text.lower() and "README.md" not in found:
        found.append("README.md")
    return found


def _required_artifact_alternatives(
    task: str, acceptance_criteria: list[str] | None, required_files: list[str]
) -> list[dict]:
    text = _all_text(task, acceptance_criteria)
    artifacts: list[dict] = []
    if "docker compose" in text.lower() or "compose" in text.lower():
        if not any(
            path.endswith(("compose.yaml", "docker-compose.yml", "compose.yml"))
            for path in required_files
        ):
            artifacts.append(
                {
                    "name": "docker-compose",
                    "any_of": ["compose.yaml", "docker-compose.yml", "compose.yml"],
                }
            )
    return artifacts


def _public_symbols_from_sources(workspace: Path) -> set[str]:
    symbols: set[str] = set()
    for path in sorted(workspace.rglob("*.py")):
        if not path.is_file():
            continue
        try:
            relative = path.relative_to(workspace)
        except ValueError:
            continue
        if any(part in SKIP_PARTS for part in relative.parts):
            continue
        if relative.as_posix() in EXCLUDED_FILES:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except (OSError, SyntaxError, UnicodeDecodeError, ValueError):
            continue
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                symbols.add(node.name)
            elif isinstance(node, ast.ClassDef):
                symbols.add(node.name)
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        symbols.add(item.name)
    return symbols


def _acceptance_symbol_checks(
    workspace: Path,
    task: str,
    acceptance_criteria: list[str] | None,
    required_files: list[str],
) -> list[dict]:
    if not acceptance_criteria:
        return []
    text = "\n".join([task, *acceptance_criteria])
    if ".py" not in text:
        return []
    symbols = _public_symbols_from_sources(workspace)
    checks: list[dict] = []
    seen: set[str] = set()
    for criterion in acceptance_criteria:
        if not any(token in criterion for token in ("追加", "抽出", "実装", "->")):
            continue
        for name in PYTHON_FUNCTION_PATTERN.findall(criterion):
            if name in seen or name in COMMON_CALL_NAMES or name.startswith("_"):
                continue
            if not name.islower():
                continue
            seen.add(name)
            checks.append(
                {
                    "name": f"symbol:{name}",
                    "ok": name in symbols,
                    "detail": "公開シンボルが存在します"
                    if name in symbols
                    else f"必須シンボルが見つかりません: {name}",
                }
            )
    return checks


def _latest_test_outcome(tests: list[dict]) -> str | None:
    for test in reversed(tests or []):
        if isinstance(test, dict) and test.get("outcome"):
            return str(test["outcome"])
    return None


def verify_task_completion(
    *,
    task: str,
    workspace: Path,
    before_files: dict[str, str],
    tests: list[dict],
    api_contract: dict,
    test_integrity: dict,
    api_preservation_required: bool,
    acceptance_criteria: list[str] | None = None,
    test_command_detected: bool | None = None,
) -> dict:
    workspace = workspace.resolve()
    after_files = snapshot_workspace_files(workspace)
    changes = compare_workspace_files(before_files, after_files)
    checks: list[dict] = []
    reasons: list[str] = []

    latest_outcome = _latest_test_outcome(tests)
    tests_passed = latest_outcome == "passed"
    tests_required = task_requires_tests(
        task,
        acceptance_criteria=acceptance_criteria,
        test_command_detected=(
            bool(test_command_detected)
            if test_command_detected is not None
            else bool(tests)
        ),
        has_test_results=bool(tests),
    )
    changes_required = task_requires_changes(
        task,
        acceptance_criteria=acceptance_criteria,
        tests_passed=tests_passed,
    )
    required_files = extract_required_files(task, acceptance_criteria)
    verifiable_workspace = bool(before_files or after_files or required_files)

    if changes_required and verifiable_workspace:
        ok = changes["changed"]
        detail = (
            "ワークスペース差分を確認しました"
            if ok
            else "変更が必要なタスクですがワークスペース差分がありません"
        )
        checks.append({"name": "workspace_diff", "ok": ok, "detail": detail})
        if not ok:
            reasons.append(detail)
    else:
        detail = (
            "変更不要またはテスト成功済みのため差分は必須ではありません"
            if not verifiable_workspace
            else "変更不要またはテスト成功済みのため差分は必須ではありません"
        )
        checks.append({"name": "workspace_diff", "ok": True, "detail": detail})
    missing_files = [
        path for path in required_files if not (workspace / path).is_file()
    ]
    artifact_checks: list[dict] = []
    for artifact in _required_artifact_alternatives(
        task, acceptance_criteria, required_files
    ):
        present = any(
            (workspace / candidate).is_file() for candidate in artifact["any_of"]
        )
        artifact_checks.append(
            {
                "name": artifact["name"],
                "ok": present,
                "detail": "存在します"
                if present
                else "必須成果物が見つかりません: " + " または ".join(artifact["any_of"]),
            }
        )
    missing_artifacts = [item for item in artifact_checks if not item["ok"]]
    files_ok = not missing_files and not missing_artifacts
    if required_files or artifact_checks:
        detail = (
            "必須ファイルを確認しました"
            if files_ok
            else "必須ファイルが不足しています: "
            + ", ".join(missing_files)
            + (
                (" / " if missing_files and missing_artifacts else "")
                + ", ".join(item["name"] for item in missing_artifacts)
                if missing_artifacts
                else ""
            )
        )
        checks.append(
            {
                "name": "required_files",
                "ok": files_ok,
                "detail": detail,
                "required_files": required_files,
                "missing": missing_files,
                "artifacts": artifact_checks,
            }
        )
        if not files_ok:
            reasons.append(detail)
    else:
        checks.append(
            {
                "name": "required_files",
                "ok": True,
                "detail": "タスクに必須ファイル指定はありません",
                "required_files": [],
                "missing": [],
                "artifacts": [],
            }
        )

    if tests_required:
        tests_ok = tests_passed
        if latest_outcome is None:
            detail = "テストが必要ですがテストが実行されていません"
        elif latest_outcome == "no_tests":
            detail = "テストコマンドを検出しましたがテストが1件も実行されていません"
        elif latest_outcome == "passed":
            detail = "テストが成功しました"
        else:
            detail = f"テストが成功していません: {latest_outcome}"
        checks.append(
            {
                "name": "tests",
                "ok": tests_ok,
                "detail": detail,
                "required": True,
                "outcome": latest_outcome,
            }
        )
        if not tests_ok:
            reasons.append(detail)
    else:
        checks.append(
            {
                "name": "tests",
                "ok": True,
                "detail": "対象テストなし",
                "required": False,
                "outcome": latest_outcome,
            }
        )

    api_compatible = bool(api_contract.get("compatible", True))
    api_ok = api_compatible or not api_preservation_required
    if api_ok:
        api_detail = (
            "公開API互換性を確認しました"
            if api_preservation_required
            else "公開API互換性の維持指定なし"
        )
    else:
        details = ", ".join(
            f"{item.get('path')}:{item.get('symbol')}"
            for item in api_contract.get("breaking_changes", [])[:5]
        )
        api_detail = "既存公開APIの互換性が壊れています: " + details
    checks.append(
        {
            "name": "public_api",
            "ok": api_ok,
            "detail": api_detail,
            "required": bool(api_preservation_required),
        }
    )
    if not api_ok:
        reasons.append(api_detail)

    integrity_ok = bool(test_integrity.get("unchanged", True))
    checks.append(
        {
            "name": "existing_tests",
            "ok": integrity_ok,
            "detail": "既存テストは変更されていません"
            if integrity_ok
            else "既存テストが変更または削除されました",
        }
    )
    if not integrity_ok:
        reasons.append("既存テストが変更または削除されました")

    acceptance_checks = _acceptance_symbol_checks(
        workspace, task, acceptance_criteria, required_files
    )
    failed_acceptance = [item for item in acceptance_checks if not item["ok"]]
    for item in failed_acceptance:
        reasons.append(item["detail"])
    checks.append(
        {
            "name": "acceptance_criteria",
            "ok": not failed_acceptance,
            "detail": "公開受け入れ条件を確認しました"
            if not failed_acceptance
            else "公開受け入れ条件が未達です",
            "checks": acceptance_checks,
        }
    )

    return {
        "ok": not reasons,
        "reasons": reasons,
        "checks": checks,
        "changed_files": {
            "changed": changes["changed"],
            "added": changes["added"],
            "modified": changes["modified"],
            "removed": changes["removed"],
        },
        "required_files": required_files,
        "missing_files": missing_files,
        "tests_required": tests_required,
        "latest_test_outcome": latest_outcome,
        "changes_required": changes_required,
        "api_preservation_required": bool(api_preservation_required),
        "acceptance_criteria_count": len(acceptance_criteria or []),
    }


def build_completion_feedback(
    verification: dict, *, remaining_steps: int, max_steps: int
) -> str:
    reasons = verification.get("reasons") or ["完了条件を満たしていません"]
    lines = [
        "完了検証に失敗しました。final を返さず、不足している作業だけを続けてください。",
        "未達条件:",
        *[f"- {reason}" for reason in reasons[:8]],
        f"残りステップ: {remaining_steps}/{max_steps}",
    ]
    if any("テスト" in reason for reason in reasons):
        lines.append(
            "テストが成功していない場合は run_tests を再実行し、失敗分析に基づいて実装を修正してください。"
        )
    if any("差分" in reason for reason in reasons):
        lines.append(
            "ファイルを変更していない場合は、対象ファイルを read_file で確認してから"
            " edit_file / write_file で最小修正してください。"
        )
    if any("ファイル" in reason for reason in reasons):
        lines.append(
            "不足している必須ファイルを作成し、必要な内容を実装してください。"
        )
    if any("公開API" in reason for reason in reasons):
        lines.append(
            "既存の公開関数名・引数・戻り値・例外・既存テストを維持するよう実装側を戻してください。"
        )
    if remaining_steps <= 2:
        lines.append(
            "残りステップが少ないため、探索を増やさず不足条件の修正と検証を優先してください。"
        )
    return "\n".join(lines)
