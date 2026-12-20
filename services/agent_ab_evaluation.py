"""Coding Agent 単独と Coding Agent + Multi-Agent Review の A/B 評価。"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from agents.agent_company import DesignError, build_design_review
from agents.local_coding_agent import (
    CodingAgentRunError,
    LocalCodingAgent,
    resolve_workspace,
    slugify,
)
from core.coding_requirements import RequirementError, analyze_requirements
from core.coding_review import CodingReviewError, review_coding_result
from core.config import Settings
from core.llm import LLMProvider, provider_from_settings
from services.coding_e2e import (
    CodingE2EError,
    _prepare_backend,
    _run_backend_tests,
    _run_command,
)
from services.web_app_generator import (
    WebAppError,
    detect_web_app_kind,
    generate_web_app,
)


class AgentEvaluationError(Exception):
    """A/B 評価の前提・実行エラー。"""


def _parse_test_counts(output: str) -> dict:
    passed = sum(
        int(value) for value in re.findall(r"(\d+)\s+passed\b", output, re.IGNORECASE)
    )
    failed = sum(
        int(value) for value in re.findall(r"(\d+)\s+failed\b", output, re.IGNORECASE)
    )
    errors = sum(
        int(value)
        for value in re.findall(r"(\d+)\s+errors?\b", output, re.IGNORECASE)
    )
    return {"passed": passed, "failed": failed, "errors": errors}


def _seed_workspace(workspace: Path, task: str) -> dict | None:
    try:
        kind = detect_web_app_kind(task)
    except WebAppError:
        return None
    try:
        generated = generate_web_app(workspace, task)
    except WebAppError as exc:
        raise AgentEvaluationError(str(exc)) from exc
    return {
        "kind": kind,
        "title": generated.title,
        "files": list(generated.files),
    }


def _agent_prompt(task: str, seeded: dict | None) -> str:
    if not seeded:
        return task.strip()
    label = "筋トレ管理" if seeded.get("kind") == "fitness" else "TODO"
    return (
        f"元の要件: {task}\n"
        f"生成済み {label} アプリの backend で pytest を実行し、"
        "失敗があれば最小修正で通してください。変更が不要なら変更しないでください。"
    )


def _remediation_prompt(task: str, review: dict) -> str:
    concerns: list[str] = []
    for item in review.get("reviews") or []:
        role_name = item.get("role_name") or item.get("role") or "reviewer"
        for concern in item.get("concerns") or []:
            concerns.append(f"- [{role_name}] {concern}")
    lines = [
        f"元の要件: {task}",
        "Multi-Agent Review が修正を要求しました。以下の指摘を確認し、",
        "必要な最小修正を行ってテストを通してください。",
        f"判定: {review.get('decision_label') or review.get('decision')}",
        f"サマリ: {review.get('summary') or ''}",
    ]
    if concerns:
        lines.append("指摘:")
        lines.extend(concerns)
    return "\n".join(lines)


def _run_agent_once(
    settings: Settings,
    provider: LLMProvider,
    model: str,
    workspace: Path,
    prompt: str,
    *,
    max_steps: int,
    max_fixes: int,
    timeout_sec: float,
) -> dict:
    agent = LocalCodingAgent(
        provider,
        model=model,
        workspace=workspace,
        log_file=settings.data_root / "logs" / "coding_agent.jsonl",
        max_steps=max_steps,
        max_fixes=max_fixes,
        timeout_sec=timeout_sec,
    )
    try:
        return agent.run(prompt).to_dict()
    except CodingAgentRunError as exc:
        return {
            "status": "error",
            "summary": "",
            "workspace": str(workspace),
            "model": model,
            "steps": 0,
            "tool_calls": [],
            "files_changed": [],
            "tests": [],
            "fixes": 0,
            "duplicate_calls": 0,
            "errors": [str(exc)],
            "duration_ms": 0,
            "llm_calls": 0,
            "tokens_in": 0,
            "tokens_out": 0,
            "inference_ms": 0,
        }


def _run_review_once(
    workspace: Path,
    task: str,
    requirements,
    agent_result: dict,
) -> dict:
    started = time.perf_counter()
    try:
        design = build_design_review(task, requirements=requirements).to_dict()
        review = review_coding_result(workspace, agent_result, design=design)
    except (DesignError, CodingReviewError) as exc:
        return {
            "design": None,
            "review": {
                "decision": "error",
                "decision_label": "レビューエラー",
                "requires_user_approval": True,
                "summary": str(exc),
                "reviews": [],
            },
            "error": str(exc),
            "duration_ms": int((time.perf_counter() - started) * 1000),
        }
    return {
        "design": design,
        "review": review,
        "error": None,
        "duration_ms": int((time.perf_counter() - started) * 1000),
    }


def _verify_workspace(
    workspace: Path,
    seeded_kind: str | None,
    verify_command: list[str] | None,
    install: bool,
) -> dict:
    started = time.perf_counter()
    if seeded_kind in ("todo", "fitness"):
        backend = workspace / "backend"
        try:
            python = _prepare_backend(workspace, install=install)
            result = _run_backend_tests(python, backend)
            counts = _parse_test_counts(result.get("output", ""))
            return {
                "ok": bool(result.get("ok")),
                "kind": "backend_pytest",
                "command": result.get("command"),
                "cwd": str(backend),
                "returncode": result.get("returncode"),
                "output": result.get("output", ""),
                **counts,
                "duration_ms": int((time.perf_counter() - started) * 1000),
            }
        except CodingE2EError as exc:
            return {
                "ok": False,
                "kind": "backend_pytest",
                "command": None,
                "cwd": str(backend),
                "returncode": 127,
                "output": str(exc),
                "passed": 0,
                "failed": 0,
                "errors": 1,
                "duration_ms": int((time.perf_counter() - started) * 1000),
            }
    command = (
        list(verify_command)
        if verify_command
        else [sys.executable, "-m", "pytest", "-o", "addopts=", "-q"]
    )
    result = _run_command(command, cwd=workspace, timeout=300)
    counts = _parse_test_counts(result.get("output", ""))
    return {
        "ok": result.get("returncode") == 0,
        "kind": "command",
        "command": result.get("command"),
        "cwd": str(workspace),
        "returncode": result.get("returncode"),
        "output": result.get("output", ""),
        **counts,
        "duration_ms": int((time.perf_counter() - started) * 1000),
    }


def _review_findings(review: dict | None, design: dict | None) -> tuple[int, int]:
    non_security: set[str] = set()
    security: set[str] = set()
    design_obj = (review or {}).get("design") or design or {}
    for opinion in design_obj.get("opinions") or []:
        if opinion.get("role") != "security_engineer":
            continue
        for concern in opinion.get("concerns") or []:
            security.add(str(concern))
    for item in (review or {}).get("reviews") or []:
        target = security if item.get("role") == "security_engineer" else non_security
        for concern in item.get("concerns") or []:
            target.add(str(concern))
    return len(non_security), len(security)


def _aggregate_runs(runs: list[dict]) -> dict:
    files = sorted({str(item) for run in runs for item in (run.get("files_changed") or [])})
    errors = [str(item) for run in runs for item in (run.get("errors") or [])]
    return {
        "statuses": [str(run.get("status") or "error") for run in runs],
        "steps": sum(int(run.get("steps") or 0) for run in runs),
        "fixes": sum(int(run.get("fixes") or 0) for run in runs),
        "duplicate_calls": sum(int(run.get("duplicate_calls") or 0) for run in runs),
        "duration_ms": sum(int(run.get("duration_ms") or 0) for run in runs),
        "inference_ms": sum(int(run.get("inference_ms") or 0) for run in runs),
        "llm_calls": sum(int(run.get("llm_calls") or 0) for run in runs),
        "tokens_in": sum(int(run.get("tokens_in") or 0) for run in runs),
        "tokens_out": sum(int(run.get("tokens_out") or 0) for run in runs),
        "files_changed": files,
        "errors": errors,
    }


def _arm_metrics(
    *,
    agent_runs: list[dict],
    verification: dict,
    review_findings: int,
    security_findings: int,
    implementation_time_ms: int,
    review_time_ms: int,
) -> dict:
    aggregate = _aggregate_runs(agent_runs)
    passed = int(verification.get("passed") or 0)
    failed = int(verification.get("failed") or 0)
    errors = int(verification.get("errors") or 0)
    total = passed + failed + errors
    rate = round(passed / total, 3) if total else 0.0
    tokens_in = aggregate["tokens_in"]
    tokens_out = aggregate["tokens_out"]
    return {
        "test_success_rate": rate,
        "tests_passed": passed,
        "tests_failed": failed,
        "tests_errors": errors,
        "tests_ok": bool(verification.get("ok")),
        "bugs_found": failed + errors + review_findings,
        "review_findings": review_findings,
        "security_findings": security_findings,
        "implementation_time_ms": implementation_time_ms,
        "agent_duration_ms": aggregate["duration_ms"],
        "inference_time_ms": aggregate["inference_ms"],
        "review_time_ms": review_time_ms,
        "verification_time_ms": int(verification.get("duration_ms") or 0),
        "total_time_ms": implementation_time_ms + int(verification.get("duration_ms") or 0),
        "token_usage": {
            "input": tokens_in,
            "output": tokens_out,
            "total": tokens_in + tokens_out,
        },
        "llm_calls": aggregate["llm_calls"],
        "steps": aggregate["steps"],
        "fixes": aggregate["fixes"],
        "duplicate_calls": aggregate["duplicate_calls"],
        "files_changed": aggregate["files_changed"],
        "agent_statuses": aggregate["statuses"],
        "errors": aggregate["errors"],
    }


def _run_arm(
    settings: Settings,
    *,
    arm: str,
    strategy: str,
    workspace: Path,
    task: str,
    prompt: str,
    seeded: dict | None,
    provider: LLMProvider,
    model: str,
    max_steps: int,
    max_fixes: int,
    timeout_sec: float,
    verify_command: list[str] | None,
    install: bool,
    requirements,
) -> dict:
    code_workspace = workspace / "backend" if seeded else workspace
    seeded_kind = seeded.get("kind") if seeded else None
    implementation_started = time.perf_counter()
    agent_runs = [
        _run_agent_once(
            settings,
            provider,
            model,
            code_workspace,
            prompt,
            max_steps=max_steps,
            max_fixes=max_fixes,
            timeout_sec=timeout_sec,
        )
    ]
    review_runs: list[dict] = []
    review_time_ms = 0
    remediation_skipped_reason: str | None = None
    final_review_info: dict | None = None
    if arm == "B":
        review_info = _run_review_once(
            code_workspace, task, requirements, agent_runs[-1]
        )
        review_runs.append(review_info)
        review_time_ms += int(review_info.get("duration_ms") or 0)
        final_review_info = review_info
        review_payload = review_info.get("review") or {}
        if review_payload.get("requires_user_approval"):
            remediation_skipped_reason = "user_approval_required"
        elif review_payload.get("decision") == "request_changes":
            remediation = _run_agent_once(
                settings,
                provider,
                model,
                code_workspace,
                _remediation_prompt(task, review_payload),
                max_steps=max_steps,
                max_fixes=max_fixes,
                timeout_sec=timeout_sec,
            )
            agent_runs.append(remediation)
            union_files = sorted(
                {
                    str(item)
                    for run in agent_runs
                    for item in (run.get("files_changed") or [])
                }
            )
            review_target = dict(remediation)
            review_target["files_changed"] = union_files
            review_info_after = _run_review_once(
                code_workspace, task, requirements, review_target
            )
            review_runs.append(review_info_after)
            review_time_ms += int(review_info_after.get("duration_ms") or 0)
            final_review_info = review_info_after
    implementation_time_ms = int((time.perf_counter() - implementation_started) * 1000)

    verification = _verify_workspace(workspace, seeded_kind, verify_command, install)
    final_review = (final_review_info or {}).get("review") if arm == "B" else None
    final_design = (final_review_info or {}).get("design") if arm == "B" else None
    review_findings, security_findings = (
        _review_findings(final_review, final_design) if arm == "B" else (0, 0)
    )
    metrics = _arm_metrics(
        agent_runs=agent_runs,
        verification=verification,
        review_findings=review_findings,
        security_findings=security_findings,
        implementation_time_ms=implementation_time_ms,
        review_time_ms=review_time_ms,
    )
    return {
        "arm": arm,
        "strategy": strategy,
        "workspace": str(workspace),
        "code_workspace": str(code_workspace),
        "seeded": seeded,
        "model": model,
        "prompt": prompt,
        "agent_runs": agent_runs,
        "review_runs": review_runs,
        "design_review": final_design,
        "review": final_review,
        "verification": verification,
        "metrics": metrics,
        "remediation_skipped_reason": remediation_skipped_reason,
        "safety": {
            "workspace_isolated": True,
            "existing_project_modified": False,
            "commit_push_pr": False,
            "external_api": False,
        },
    }


def _default_prefix(task: str, model: str) -> str:
    digest = hashlib.sha256(f"{task}:{model}".encode()).hexdigest()[:8]
    return f"ab-{slugify(model)}-{digest}"


def _delta(numeric_a: float, numeric_b: float) -> int | float:
    value = round(numeric_b - numeric_a, 3)
    return int(value) if isinstance(numeric_a, int) and isinstance(numeric_b, int) else value


def run_ab_evaluation(
    settings: Settings,
    *,
    task: str,
    model: str,
    workspace_prefix: str | None = None,
    provider: LLMProvider | None = None,
    max_steps: int = 8,
    max_fixes: int = 3,
    timeout_sec: float = 180.0,
    verify_command: list[str] | None = None,
    install: bool = True,
) -> dict:
    if not task.strip():
        raise AgentEvaluationError("タスクが空です")
    try:
        requirements = analyze_requirements(task)
    except RequirementError as exc:
        raise AgentEvaluationError(str(exc)) from exc
    if not model.strip():
        raise AgentEvaluationError("model が空です")
    prefix = slugify(workspace_prefix or _default_prefix(task, model), fallback="ab-eval")
    run_provider = provider or provider_from_settings(settings)
    workspaces: dict[str, Path] = {}
    seeded_info: dict[str, dict | None] = {}
    for arm, suffix in (("A", "a-single"), ("B", "b-review")):
        name = f"{prefix}-{suffix}"
        try:
            workspace = resolve_workspace(settings.data_root / "workspace", name, task)
        except CodingAgentRunError as exc:
            raise AgentEvaluationError(str(exc)) from exc
        if any(workspace.iterdir()):
            raise AgentEvaluationError(
                f"既存ワークスペースは変更しません: {workspace}"
                "（新しい --workspace 接頭辞を指定してください）"
            )
        workspaces[arm] = workspace
        seeded_info[arm] = _seed_workspace(workspace, task)
    if seeded_info["A"] != seeded_info["B"]:
        raise AgentEvaluationError("A/B の初期ワークスペース条件が一致しません")
    seeded = seeded_info["A"]
    prompt = _agent_prompt(task, seeded)

    arm_a = _run_arm(
        settings,
        arm="A",
        strategy="coding_agent_only",
        workspace=workspaces["A"],
        task=task,
        prompt=prompt,
        seeded=seeded,
        provider=run_provider,
        model=model,
        max_steps=max_steps,
        max_fixes=max_fixes,
        timeout_sec=timeout_sec,
        verify_command=verify_command,
        install=install,
        requirements=requirements,
    )
    arm_b = _run_arm(
        settings,
        arm="B",
        strategy="coding_agent_multi_agent_review",
        workspace=workspaces["B"],
        task=task,
        prompt=prompt,
        seeded=seeded,
        provider=run_provider,
        model=model,
        max_steps=max_steps,
        max_fixes=max_fixes,
        timeout_sec=timeout_sec,
        verify_command=verify_command,
        install=install,
        requirements=requirements,
    )

    metrics_a = arm_a["metrics"]
    metrics_b = arm_b["metrics"]
    report_path = settings.data_root / "workspace" / f"{prefix}-ab-report.json"
    report = {
        "evaluation": "coding_agent_single_vs_multi_agent_review",
        "generated_at": datetime.now(UTC).isoformat(),
        "task": task,
        "model": model,
        "workspace_prefix": prefix,
        "report_file": str(report_path),
        "conditions": {
            "same_model": arm_a["model"] == arm_b["model"],
            "same_prompt": arm_a["prompt"] == arm_b["prompt"],
            "same_tests": arm_a["verification"].get("kind")
            == arm_b["verification"].get("kind"),
            "same_baseline": seeded_info["A"] == seeded_info["B"],
            "separate_workspaces": workspaces["A"] != workspaces["B"],
            "execution_order": ["A", "B"],
            "review_type": "deterministic_multi_agent_review",
            "llm_review_tokens": 0,
        },
        "criteria": {
            "test_success_rate": "final verification passed / total tests (0 if no tests)",
            "bugs_found": "verification failed + errors + unique non-security code-review concerns",
            "security_findings": "unique security concerns from design review and code review",
            "implementation_time_ms": "wall time for coding, review, and optional remediation",
            "inference_time_ms": "sum of LLM calls' measured wall time",
            "token_usage": "sum of prompt_eval_count (input) and eval_count (output)",
            "fixes": "sum of Coding Agent test-failure fix attempts",
        },
        "results": {"A": arm_a, "B": arm_b},
        "deltas": {
            "test_success_rate": _delta(
                metrics_a["test_success_rate"], metrics_b["test_success_rate"]
            ),
            "bugs_found": _delta(metrics_a["bugs_found"], metrics_b["bugs_found"]),
            "security_findings": _delta(
                metrics_a["security_findings"], metrics_b["security_findings"]
            ),
            "implementation_time_ms": _delta(
                metrics_a["implementation_time_ms"], metrics_b["implementation_time_ms"]
            ),
            "inference_time_ms": _delta(
                metrics_a["inference_time_ms"], metrics_b["inference_time_ms"]
            ),
            "token_usage_total": _delta(
                metrics_a["token_usage"]["total"], metrics_b["token_usage"]["total"]
            ),
            "fixes": _delta(metrics_a["fixes"], metrics_b["fixes"]),
        },
        "notes": [
            "Multi-Agent Review が有利と仮定せず、実測値と差分のみを記録する。",
            "総合的な勝敗判定は行わず、指標ごとに確認する。",
            "B の remediation は review decision が request_changes かつ"
            " user approval 不要の場合のみ最大1回実行する。",
            "A/B は同じローカルモデル・同じ初期プロンプト・同じ検証条件を使用する。",
            "実行順は A→B 固定。ローカルモデルのウォームアップやキャッシュの影響を受け得るため、"
            "時間指標は参考値として扱う。",
        ],
    }
    try:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError as exc:
        raise AgentEvaluationError(f"評価レポートを保存できません: {exc}") from exc
    return report
