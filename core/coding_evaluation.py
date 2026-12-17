"""ローカル Coding Agent のモデル別実行結果を比較する。"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ModelResult:
    model: str
    workspace: str
    status: str
    steps: int
    fixes: int
    duplicate_calls: int
    duration_ms: int
    files_changed: int
    tests_passed: int
    tests_failed: int
    tests_error: int
    tool_calls: int
    tool_ok: int
    score: int
    errors: tuple[str, ...]

    def to_dict(self) -> dict:
        rate = round(self.tool_ok / self.tool_calls, 3) if self.tool_calls else 0.0
        return {
            "model": self.model,
            "workspace": self.workspace,
            "status": self.status,
            "steps": self.steps,
            "fixes": self.fixes,
            "duplicate_calls": self.duplicate_calls,
            "duration_ms": self.duration_ms,
            "files_changed": self.files_changed,
            "tests_passed": self.tests_passed,
            "tests_failed": self.tests_failed,
            "tests_error": self.tests_error,
            "tool_calls": self.tool_calls,
            "tool_ok": self.tool_ok,
            "tool_success_rate": rate,
            "score": self.score,
            "errors": list(self.errors),
        }


def summarize_model_result(model: str, result: dict) -> ModelResult:
    """CodingAgentResult の dict から比較用の指標を作る。"""
    tests = result.get("tests") or []
    passed = sum(1 for item in tests if item.get("outcome") == "passed")
    failed = sum(1 for item in tests if item.get("outcome") == "failed")
    errors = sum(1 for item in tests if item.get("outcome") == "error")
    tool_calls = result.get("tool_calls") or []
    tool_ok = sum(1 for item in tool_calls if item.get("ok"))
    status = str(result.get("status") or "error")
    fixes = int(result.get("fixes") or 0)
    duplicates = int(result.get("duplicate_calls") or 0)
    files = len(result.get("files_changed") or [])
    score = 0
    if status == "completed":
        score += 40
    if any(item.get("outcome") == "passed" for item in tests):
        score += 30
    if files:
        score += 10
    reliability = max(0, 20 - fixes * 4 - duplicates * 2)
    if failed or errors:
        reliability = 0
    score += reliability
    return ModelResult(
        model=model,
        workspace=str(result.get("workspace") or ""),
        status=status,
        steps=int(result.get("steps") or 0),
        fixes=fixes,
        duplicate_calls=duplicates,
        duration_ms=int(result.get("duration_ms") or 0),
        files_changed=files,
        tests_passed=passed,
        tests_failed=failed,
        tests_error=errors,
        tool_calls=len(tool_calls),
        tool_ok=tool_ok,
        score=score,
        errors=tuple(str(item) for item in (result.get("errors") or [])),
    )


def rank_model_results(results: list[ModelResult]) -> list[dict]:
    """スコア、完了、テスト成功、速度の順で順位付けする。"""
    ordered = sorted(
        results,
        key=lambda item: (
            item.score,
            item.status == "completed",
            item.tests_passed > 0,
            -item.duration_ms,
        ),
        reverse=True,
    )
    ranked = []
    for index, item in enumerate(ordered, 1):
        row = item.to_dict()
        row["rank"] = index
        ranked.append(row)
    return ranked


def comparison_payload(results: list[ModelResult]) -> dict:
    return {
        "criteria": "score (completed 40 / tests passed 30 / files 10 / reliability 20), then duration",
        "results": rank_model_results(results),
    }
