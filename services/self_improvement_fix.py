"""承認済み自己改善案を隔離 worktree で安全に検証する fix pipeline。"""

from __future__ import annotations

import re
import subprocess
import time
from datetime import datetime
from pathlib import Path

from agents.coding_agent import resolve_repo
from core.coding_requirements import RequirementError, analyze_requirements
from core.config import Settings
from core.llm import LLMProvider
from services.autonomous_development import (
    DEFAULT_MAX_FIXES,
    DEFAULT_MAX_STEPS,
    DEFAULT_TIMEOUT_SEC,
    create_isolated_worktree,
    review_findings,
    review_workspace_changes,
    run_isolated_agent,
    run_workspace_tests,
)
from services.failure_learning import sanitize_text
from services.self_improvement import (
    SelfImprovementError,
    assess_self_improvement_risk,
    expected_change_paths,
    finish_self_improvement_fix,
    out_of_scope_changes,
    start_self_improvement_fix,
)
from services.self_improvement_regression import (
    capture_baseline,
    capture_candidate_snapshot,
    evaluate_regression_guard,
)


class FixPipelineError(Exception):
    """Fix pipeline の前提・実行エラー。"""


def _safe_suffix(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "-", str(value or "")).strip("-")
    return cleaned[:100] or "self-improvement-fix"


def _build_task(state: dict, allowed_paths: list[str]) -> str:
    proposal = state.get("proposal") or {}
    acceptance = proposal.get("acceptance_criteria") or []
    lines = [
        "承認済みの自己改善提案を、指定された変更範囲だけを変更して実装し、テストを通してください。",
        f"問題概要: {proposal.get('overview') or ''}",
        f"推定原因: {proposal.get('suspected_cause') or ''}",
        f"改善案: {proposal.get('proposed_improvement') or ''}",
        "受け入れ条件: " + (" / ".join(str(item) for item in acceptance) or "なし"),
        "変更してよいパス: " + ", ".join(allowed_paths),
        "これ以外のパスは変更しないでください。",
        "commit、push、PR作成、merge、外部公開、本番デプロイは禁止です。",
    ]
    return "\n".join(lines)


def _build_plan(task: str, allowed_paths: list[str]) -> dict:
    try:
        requirements = analyze_requirements(task)
    except RequirementError as exc:
        raise FixPipelineError(f"実装計画を作成できません: {exc}") from exc
    plan = requirements.to_dict()
    plan["allowed_paths"] = list(allowed_paths)
    return plan


def _agent_task(task: str, plan: dict) -> str:
    lines = [task, "", "実装計画:"]
    for item in plan.get("tasks") or []:
        lines.append(f"- {item}")
    lines.append("実装後に対象テストを実行し、変更範囲内で修正してください。")
    return "\n".join(lines)


RUNTIME_ARTIFACT_PARTS = {".pytest_cache", ".ruff_cache", "__pycache__"}


def _is_runtime_artifact(relative: str) -> bool:
    parts = Path(relative).parts
    if any(part in RUNTIME_ARTIFACT_PARTS for part in parts):
        return True
    return relative.endswith((".pyc", ".pyo"))


def _changed_files(workspace: Path) -> list[str]:
    try:
        completed = subprocess.run(
            ["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"],
            cwd=workspace,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise FixPipelineError("変更ファイル一覧を取得できません") from exc
    if completed.returncode != 0:
        raise FixPipelineError("変更ファイル一覧を取得できません")
    entries = completed.stdout.split("\0")
    files: set[str] = set()
    index = 0
    while index < len(entries):
        entry = entries[index]
        index += 1
        if not entry or len(entry) < 4:
            continue
        status = entry[:2]
        if not _is_runtime_artifact(entry[3:]):
            files.add(entry[3:])
        if ("R" in status or "C" in status) and index < len(entries):
            if entries[index] and not _is_runtime_artifact(entries[index]):
                files.add(entries[index])
            index += 1
    return sorted(item for item in files if item)


def _safe_tests(raw: dict) -> dict:
    return {
        "ok": bool(raw.get("ok")),
        "passed": int(raw.get("passed") or 0),
        "failed": int(raw.get("failed") or 0),
        "errors": int(raw.get("errors") or 0),
        "returncode": raw.get("returncode"),
        "duration_ms": int(raw.get("duration_ms") or 0),
    }


def _safe_review(raw: dict, findings: dict) -> dict:
    items = [
        sanitize_text(item, limit=200)
        for item in (findings.get("items") or [])[:10]
    ]
    return {
        "decision": sanitize_text(raw.get("decision") or "blocked", limit=40),
        "decision_label": sanitize_text(raw.get("decision_label") or "", limit=80),
        "requires_user_approval": bool(raw.get("requires_user_approval")),
        "summary": sanitize_text(raw.get("summary") or "", limit=240),
        "findings": [item for item in items if item],
        "findings_count": int(findings.get("count") or 0),
        "security_findings_count": int(findings.get("security_count") or 0),
    }


def _security_result(review: dict, findings: dict) -> dict:
    count = int(findings.get("security_count") or 0)
    decision = "approved" if count == 0 and review["decision"] in {"approve", "approve_with_comments"} else "blocked"
    if review.get("requires_user_approval"):
        decision = "blocked"
    return {
        "decision": decision,
        "findings": count,
        "requires_user_approval": bool(review.get("requires_user_approval")),
    }


def _review_ok(review: dict, security: dict) -> bool:
    return (
        review.get("decision") in {"approve", "approve_with_comments"}
        and not review.get("requires_user_approval")
        and int(security.get("findings") or 0) == 0
        and security.get("decision") == "approved"
    )


def execute_approved_fix(
    settings: Settings,
    payload: dict,
    *,
    operation_id: str | None = None,
    model: str | None = None,
    provider: LLMProvider | None = None,
    max_steps: int = DEFAULT_MAX_STEPS,
    max_fixes: int = DEFAULT_MAX_FIXES,
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
    test_command: list[str] | None = None,
    now: datetime | None = None,
) -> dict:
    """承認済み run を検証し、隔離 worktree で実装・テスト・レビュー結果を保存する。"""
    started = time.perf_counter()
    state = start_self_improvement_fix(
        settings, payload, operation_id=operation_id, now=now
    )
    run_id = str(state["run_id"])
    proposal = state.get("proposal") or {}
    allowed_paths = expected_change_paths(state)
    result: dict = {
        "run_id": run_id,
        "proposal_id": str(proposal.get("id") or ""),
        "trace_id": None,
        "implementation_status": "failed",
        "changed_files": [],
        "tests": None,
        "review": None,
        "security": None,
        "failure_reasons": [],
        "duration_ms": 0,
        "regression_guard": None,
    }
    worktree: Path | None = None
    baseline: dict | None = None
    candidate_snapshot: dict | None = None
    try:
        if not allowed_paths:
            raise FixPipelineError("承認済みの変更可能パスがありません")
        task = _build_task(state, allowed_paths)
        plan = _build_plan(task, allowed_paths)
        repo = resolve_repo(settings.repo_root)
        suffix = _safe_suffix(run_id)
        worktree = settings.data_root / "worktrees" / f"self-improve-{suffix}"
        branch = f"feature/self-improve-{suffix}"
        create_isolated_worktree(
            repo, branch=branch, base="main", worktree_path=worktree
        )
        baseline = capture_baseline(
            settings, worktree, test_command=test_command, now=now
        )
        agent_result = run_isolated_agent(
            settings,
            workspace=worktree,
            task=_agent_task(task, plan),
            model=model,
            provider=provider,
            max_steps=max_steps,
            max_fixes=max_fixes,
            timeout_sec=timeout_sec,
        )
        candidate_snapshot = capture_candidate_snapshot(worktree)
        trace_id = sanitize_text(agent_result.get("trace_id") or "", limit=80)
        result["trace_id"] = trace_id or None
        changed_files = _changed_files(worktree)
        result["changed_files"] = changed_files
        violations = out_of_scope_changes(changed_files, allowed_paths)
        if violations:
            result["failure_reasons"].append(
                "承認範囲外の変更: " + ", ".join(violations[:10])
            )
            result["implementation_status"] = "blocked"
        elif str(agent_result.get("status") or "") != "completed":
            result["failure_reasons"].append("Coding Agent が完了していません")
            result["implementation_status"] = "failed"
        elif not changed_files:
            result["failure_reasons"].append("変更ファイルがありません")
            result["implementation_status"] = "failed"
        else:
            raw_tests = run_workspace_tests(worktree, test_command)
            tests = _safe_tests(raw_tests)
            result["tests"] = tests
            if not tests["ok"]:
                result["failure_reasons"].append("テストが成功していません")
            review_input = dict(agent_result)
            review_input["files_changed"] = changed_files
            raw_review = review_workspace_changes(worktree, review_input, None)
            findings = review_findings(raw_review)
            review = _safe_review(raw_review, findings)
            security = _security_result(review, findings)
            result["review"] = review
            result["security"] = security
            guard = evaluate_regression_guard(
                workspace=worktree,
                task=task,
                acceptance_criteria=list(proposal.get("acceptance_criteria") or []),
                baseline=baseline or {},
                candidate_snapshot=candidate_snapshot or {},
                tests=tests,
                actual_tests=raw_tests,
                agent_result=agent_result,
                review=review,
                security=security,
                changed_files=changed_files,
                allowed_paths=allowed_paths,
                max_steps=max_steps,
                high_risk=bool(
                    assess_self_improvement_risk(state).get(
                        "requires_additional_approval"
                    )
                ),
            )
            result["regression_guard"] = guard
            if not tests["ok"]:
                result["implementation_status"] = "failed"
            elif not _review_ok(review, security):
                result["implementation_status"] = "blocked"
                if review.get("decision") not in {"approve", "approve_with_comments"}:
                    result["failure_reasons"].append("コードレビューが承認ではありません")
                if review.get("requires_user_approval"):
                    result["failure_reasons"].append(
                        "コードレビューがユーザー承認を要求しています"
                    )
                if security.get("findings"):
                    result["failure_reasons"].append("Security 指摘があります")
                if not result["failure_reasons"]:
                    result["failure_reasons"].append("Security 判定が承認ではありません")
            else:
                result["implementation_status"] = "completed"
            if guard.get("status") == "fail":
                if result["implementation_status"] != "failed":
                    result["implementation_status"] = "blocked"
                for reason in guard.get("failure_reasons") or []:
                    detail = sanitize_text(str(reason), limit=200)
                    if detail:
                        result["failure_reasons"].append(f"回帰ガード: {detail}")
    except (FixPipelineError, SelfImprovementError) as exc:
        result["implementation_status"] = "failed"
        result["failure_reasons"].append(
            sanitize_text(str(exc), limit=240) or exc.__class__.__name__
        )
    except Exception as exc:
        result["implementation_status"] = "failed"
        result["failure_reasons"].append(f"実行エラー: {exc.__class__.__name__}")
    finally:
        result["duration_ms"] = max(0, int((time.perf_counter() - started) * 1000))
        final_state = finish_self_improvement_fix(
            settings, run_id, result, operation_id=operation_id, now=now
        )
    return final_state
