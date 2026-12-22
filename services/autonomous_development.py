"""自律開発ループ（Issue → Branch → Design → Implement → Test → Review → PR → CI → 条件付き merge）。

安全な操作（Issue 読み取り、worktree ブランチ作成、設計レビュー、隔離 worktree 内の実装、
テスト、レビュー、PR 提案、承認依頼作成）は自動実行する。
commit / push / PR 作成 / CI 待機 / merge は Approval Center の high リスク承認
（再認証 + 確認フレーズ + ワンタイム承認トークン）なしに実行しない。
既存プロジェクト・既存データは変更せず、専用 worktree と新規ブランチだけを使う。
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from agents.agent_company import DesignError, build_design_review
from agents.coding_agent import (
    CodingError,
    detect_test_command,
    fetch_issue,
    propose_branch,
    read_state,
    resolve_repo,
    slugify_task,
    validate_branch,
)
from agents.local_coding_agent import LocalCodingAgent
from core.coding_requirements import RequirementError, analyze_requirements
from core.coding_review import (
    CodingReviewError,
    build_pr_proposal,
    review_coding_result,
)
from core.config import Settings
from core.gui_write import GuiWriteStore, WriteError
from core.llm import LLMError, LLMProvider, provider_from_settings
from services.approval_flow import ApprovalError, ApprovalFlow

DEFAULT_SESSION_HASH = "autonomous-development"
DELIVERY_KIND = "dev.autonomous.deliver"
DEFAULT_MAX_STEPS = 8
DEFAULT_MAX_FIXES = 2
DEFAULT_TIMEOUT_SEC = 180.0
MAX_OUTPUT = 4000
TEST_COUNT_RE = {
    "passed": re.compile(r"(\d+)\s+passed\b", re.IGNORECASE),
    "failed": re.compile(r"(\d+)\s+(?:failed|failure)\b", re.IGNORECASE),
    "errors": re.compile(r"(\d+)\s+errors?\b", re.IGNORECASE),
}


class AutonomousDevelopmentError(Exception):
    """自律開発ループの前提・実行エラー。"""


class ApprovalRequiredError(AutonomousDevelopmentError):
    """高リスク操作に有効な承認がない。"""

    def __init__(self, message: str, request: dict | None = None):
        super().__init__(message)
        self.request = request or {}


def _utcnow() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _clip(text: str, limit: int = MAX_OUTPUT) -> str:
    return text if len(text) <= limit else text[:limit] + "\n…（省略）"


def _safe_prefix(text: str) -> str:
    slug = slugify_task(text, limit=48)
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "-", slug).strip("-")
    return cleaned[:60] or "autonomous-task"


def _read_task(task: str | None, task_file: str | None) -> str:
    if task and task_file:
        raise AutonomousDevelopmentError("--task と --task-file は同時に指定できません")
    if task_file:
        path = Path(task_file).expanduser()
        if not path.is_file():
            raise AutonomousDevelopmentError(f"タスクファイルが見つかりません: {path}")
        try:
            return path.read_text(encoding="utf-8").strip()
        except UnicodeDecodeError as exc:
            raise AutonomousDevelopmentError(f"タスクファイルを UTF-8 で読み込めません: {path}") from exc
    return (task or "").strip()


def _run_command(
    command: list[str],
    *,
    cwd: Path | None = None,
    timeout: int = 300,
) -> dict:
    started = time.perf_counter()
    try:
        completed = subprocess.run(
            command,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        returncode = completed.returncode
        output = ((completed.stdout or "") + (completed.stderr or "")).strip()
    except FileNotFoundError as exc:
        returncode = 127
        output = str(exc)
    except subprocess.TimeoutExpired as exc:
        returncode = 124
        output = f"タイムアウト: {' '.join(command)} ({exc})"
    return {
        "command": command,
        "returncode": returncode,
        "ok": returncode == 0,
        "output": _clip(output),
        "duration_ms": int((time.perf_counter() - started) * 1000),
    }


def _must_run(command: list[str], *, cwd: Path, timeout: int = 120) -> dict:
    result = _run_command(command, cwd=cwd, timeout=timeout)
    if not result["ok"]:
        raise AutonomousDevelopmentError(
            f"コマンド失敗 ({result['returncode']}): {' '.join(command)}\n{result['output']}"
        )
    return result


def _parse_test_counts(output: str) -> dict:
    counts = {}
    for name, pattern in TEST_COUNT_RE.items():
        match = pattern.search(output)
        counts[name] = int(match.group(1)) if match else 0
    return counts


def _create_worktree(repo: Path, *, branch: str, base: str, worktree_path: Path) -> dict:
    try:
        validate_branch(branch)
    except CodingError as exc:
        raise AutonomousDevelopmentError(str(exc)) from exc
    if not base or base.startswith("-") or any(ch.isspace() for ch in base):
        raise AutonomousDevelopmentError(f"不正な base ブランチです: {base}")
    if branch == base:
        raise AutonomousDevelopmentError("作業ブランチは base と異なる名前にしてください")
    state = read_state(repo, base)
    if not state.base_exists:
        raise AutonomousDevelopmentError(f"base ブランチが見つかりません: {base}")
    branch_check = _run_command(
        ["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"],
        cwd=repo,
    )
    if branch_check["returncode"] == 0:
        raise AutonomousDevelopmentError(f"ブランチが既に存在します: {branch}")
    if worktree_path.exists():
        raise AutonomousDevelopmentError(f"既存 worktree は変更しません: {worktree_path}")
    worktree_path.parent.mkdir(parents=True, exist_ok=True)
    result = _run_command(
        ["git", "worktree", "add", "-b", branch, str(worktree_path), base],
        cwd=repo,
        timeout=120,
    )
    if not result["ok"]:
        raise AutonomousDevelopmentError(
            f"worktree 作成に失敗しました: {result['output'] or result['returncode']}"
        )
    return {
        "branch": branch,
        "base": base,
        "worktree": str(worktree_path),
        "head": _run_command(["git", "rev-parse", "HEAD"], cwd=worktree_path)["output"].strip(),
        "command": result["command"],
    }


def _design_review(task: str, requirements: dict) -> dict:
    try:
        return build_design_review(task, requirements=requirements).to_dict()
    except DesignError as exc:
        raise AutonomousDevelopmentError(f"設計レビュー生成に失敗しました: {exc}") from exc


def _run_agent(
    settings: Settings,
    *,
    workspace: Path,
    task: str,
    model: str | None,
    provider: LLMProvider | None,
    max_steps: int,
    max_fixes: int,
    timeout_sec: float,
) -> dict:
    run_provider = provider
    if run_provider is None:
        try:
            run_provider = provider_from_settings(settings)
        except LLMError as exc:
            raise AutonomousDevelopmentError(f"LLM Provider を利用できません: {exc}") from exc
    agent = LocalCodingAgent(
        run_provider,
        model=model or settings.ollama_model,
        workspace=workspace,
        log_file=settings.data_root / "logs" / "coding_agent.jsonl",
        max_steps=max_steps,
        max_fixes=max_fixes,
        timeout_sec=timeout_sec,
        python_executable=sys.executable,
        failure_learning_file=settings.data_root / "logs" / "failure_learning.jsonl",
    )
    return agent.run(task).to_dict()


def _run_tests(workspace: Path, test_command: list[str] | None) -> dict:
    if test_command:
        command = list(test_command)
    else:
        detected = detect_test_command(workspace)
        if not detected:
            raise AutonomousDevelopmentError("テストコマンドを検出できませんでした")
        command = list(detected)
        if command and command[0] in ("python", "python3"):
            command[0] = sys.executable
    result = _run_command(command, cwd=workspace, timeout=600)
    output = result["output"]
    counts = _parse_test_counts(output)
    return {
        "ok": result["ok"],
        "command": result["command"],
        "returncode": result["returncode"],
        "output": output,
        "passed": counts["passed"],
        "failed": counts["failed"],
        "errors": counts["errors"],
        "duration_ms": result["duration_ms"],
    }


def _code_review(workspace: Path, agent_result: dict, design: dict | None) -> dict:
    try:
        return review_coding_result(workspace, agent_result, design=design)
    except CodingReviewError as exc:
        return {
            "decision": "blocked",
            "decision_label": "レビュー不可",
            "requires_user_approval": False,
            "summary": f"レビューを実行できません: {exc}",
            "reviews": [],
        }


def _review_findings(review: dict) -> dict:
    findings = []
    security = []
    for item in review.get("reviews") or []:
        role = item.get("role") or ""
        for concern in item.get("concerns") or []:
            findings.append(str(concern))
            if role == "security_engineer":
                security.append(str(concern))
    return {
        "count": len(dict.fromkeys(findings)),
        "security_count": len(dict.fromkeys(security)),
        "items": list(dict.fromkeys(findings))[:10],
    }


def create_isolated_worktree(
    repo: Path, *, branch: str, base: str, worktree_path: Path
) -> dict:
    return _create_worktree(repo, branch=branch, base=base, worktree_path=worktree_path)


def run_isolated_agent(
    settings: Settings,
    *,
    workspace: Path,
    task: str,
    model: str | None,
    provider: LLMProvider | None,
    max_steps: int,
    max_fixes: int,
    timeout_sec: float,
) -> dict:
    return _run_agent(
        settings,
        workspace=workspace,
        task=task,
        model=model,
        provider=provider,
        max_steps=max_steps,
        max_fixes=max_fixes,
        timeout_sec=timeout_sec,
    )


def run_workspace_tests(workspace: Path, test_command: list[str] | None) -> dict:
    return _run_tests(workspace, test_command)


def review_workspace_changes(
    workspace: Path, agent_result: dict, design: dict | None
) -> dict:
    return _code_review(workspace, agent_result, design)


def review_findings(review: dict) -> dict:
    return _review_findings(review)


def _merge_decision(
    *,
    agent_result: dict | None,
    design: dict,
    review: dict,
    tests: dict | None,
    proposal: dict | None,
) -> dict:
    reasons: list[str] = []
    if not agent_result or agent_result.get("status") != "completed":
        reasons.append("Coding Agent が completed ではありません")
    if not tests or not tests.get("ok"):
        reasons.append("テストが成功していません")
    if design.get("requires_user_approval"):
        reasons.append("設計レビューがユーザー承認を要求しています")
    if design.get("decision") not in ("approve", "approve_with_comments"):
        reasons.append(f"設計レビュー判定が承認ではありません: {design.get('decision')}")
    if review.get("requires_user_approval"):
        reasons.append("コードレビューがユーザー承認を要求しています")
    if review.get("decision") not in ("approve", "approve_with_comments"):
        reasons.append(f"コードレビュー判定が承認ではありません: {review.get('decision')}")
    files = list((agent_result or {}).get("files_changed") or [])
    if not files:
        reasons.append("変更ファイルがありません")
    if proposal is None:
        reasons.append("PR 提案を作成できません")
    return {"allowed": not reasons, "reasons": reasons}


def _request_delivery_approval(
    settings: Settings,
    payload: dict,
    *,
    session_hash: str = DEFAULT_SESSION_HASH,
) -> dict:
    try:
        flow = ApprovalFlow(settings, dry_run=True)
        detail = flow.create(
            DELIVERY_KIND,
            payload,
            session_hash,
            request_id=payload["report_id"],
        )
        operation = detail.get("operation") or {}
        operation_id = operation.get("id")
        if not operation_id:
            raise AutonomousDevelopmentError("承認操作 ID を作成できません")
        phrase = flow.store.set_confirm_phrase(operation_id, session_hash)
    except (ApprovalError, WriteError, OSError, ValueError) as exc:
        raise AutonomousDevelopmentError(f"承認依頼を作成できません: {exc}") from exc
    return {
        "operation_id": operation_id,
        "kind": DELIVERY_KIND,
        "risk": "high",
        "status": operation.get("status"),
        "session_hash": session_hash,
        "payload_hash": operation.get("payload_hash"),
        "confirm_phrase": phrase,
        "requires_reauth": True,
        "confirm_phrase_required": True,
        "approval_center": "/write",
        "preview": detail.get("preview"),
    }


def _append_log(settings: Settings, summary: dict) -> None:
    log_file = settings.data_root / "logs" / "autonomous_development.jsonl"
    try:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        with log_file.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(summary, ensure_ascii=False) + "\n")
    except OSError:
        return


def _save_report(settings: Settings, report_id: str, report: dict) -> Path:
    directory = settings.data_root / "autonomous_dev"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{report_id}-report.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _summary(report: dict) -> dict:
    design = report.get("design_review") or {}
    review = report.get("review") or {}
    tests = report.get("tests") or {}
    agent = report.get("agent") or {}
    approval = report.get("approval_request") or {}
    findings = report.get("review_findings") or {}
    timings = report.get("timings") or {}
    return {
        "timestamp": report.get("finished_at"),
        "report_id": report.get("report_id"),
        "task": _clip(str(report.get("task") or ""), 500),
        "status": report.get("status"),
        "stage": report.get("stage"),
        "source": report.get("source"),
        "branch": report.get("branch"),
        "base": report.get("base"),
        "worktree": report.get("worktree"),
        "model": report.get("model"),
        "tests": {
            "ok": bool(tests.get("ok")),
            "passed": tests.get("passed", 0),
            "failed": tests.get("failed", 0),
            "errors": tests.get("errors", 0),
        },
        "design_decision": design.get("decision"),
        "design_requires_approval": bool(design.get("requires_user_approval")),
        "design_disagreements": len(design.get("disagreements") or []),
        "team_type": (design.get("team_selection") or {}).get("task_type"),
        "team_difficulty": (
            (design.get("team_selection") or {}).get("difficulty") or {}
        ).get("level"),
        "team_risk": ((design.get("team_selection") or {}).get("risk") or {}).get("level"),
        "team_selected_roles": list(
            (design.get("team_selection") or {}).get("selected_role_keys") or []
        ),
        "team_size": (design.get("team_selection") or {}).get("team_size", 0),
        "design_disagreement_items": [
            {
                "topic": str(item.get("topic") or ""),
                "summary": str(item.get("summary") or ""),
                "requires_user_approval": bool(item.get("requires_user_approval")),
            }
            for item in (design.get("disagreements") or [])[:10]
            if isinstance(item, dict)
        ],
        "review_decision": review.get("decision"),
        "review_requires_approval": bool(review.get("requires_user_approval")),
        "review_findings": findings.get("count", 0),
        "review_finding_items": list(findings.get("items") or []),
        "security_findings": findings.get("security_count", 0),
        "merge_allowed": bool((report.get("merge_decision") or {}).get("allowed")),
        "merge_reasons": list((report.get("merge_decision") or {}).get("reasons") or []),
        "retries": {
            "fixes": agent.get("fixes", 0),
            "duplicate_calls": agent.get("duplicate_calls", 0),
            "steps": agent.get("steps", 0),
        },
        "timings": {
            "total_ms": timings.get("total_ms", 0),
            **timings,
        },
        "tokens": {
            "input": agent.get("tokens_in", 0),
            "output": agent.get("tokens_out", 0),
            "total": inc_in_out(agent.get("tokens_in"), agent.get("tokens_out")),
        },
        "approval_id": approval.get("operation_id"),
        "approval_status": approval.get("status"),
        "approval_risk": approval.get("risk"),
        "report_file": report.get("report_file"),
    }


def inc_in_out(tokens_in: object, tokens_out: object) -> int:
    try:
        return int(tokens_in or 0) + int(tokens_out or 0)
    except (TypeError, ValueError):
        return 0


def run_autonomous_development(
    settings: Settings,
    repo_path: str | Path,
    *,
    task: str | None = None,
    task_file: str | None = None,
    issue_number: int | None = None,
    base: str = "main",
    branch: str | None = None,
    workspace_prefix: str | None = None,
    model: str | None = None,
    provider: LLMProvider | None = None,
    max_steps: int = DEFAULT_MAX_STEPS,
    max_fixes: int = DEFAULT_MAX_FIXES,
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
    test_command: list[str] | None = None,
    create_worktree: bool = True,
    request_approval: bool = True,
    session_hash: str = DEFAULT_SESSION_HASH,
) -> dict:
    started = time.perf_counter()
    timings: dict = {}
    try:
        repo = resolve_repo(repo_path)
    except CodingError as exc:
        raise AutonomousDevelopmentError(str(exc)) from exc
    supplied_task = _read_task(task, task_file)
    issue = None
    if issue_number is not None:
        try:
            issue = fetch_issue(repo, issue_number)
        except CodingError as exc:
            raise AutonomousDevelopmentError(str(exc)) from exc
    if issue is not None:
        task_text = supplied_task or f"{issue['title']}\n\n{issue['body']}".strip()
        source = f"issue #{issue['number']}" + (" + task" if supplied_task else "")
    else:
        task_text = supplied_task
        source = "task"
    if not task_text:
        raise AutonomousDevelopmentError("--task / --task-file / --issue のいずれかを指定してください")
    try:
        requirements_obj = analyze_requirements(task_text)
        requirements = requirements_obj.to_dict()
    except RequirementError as exc:
        raise AutonomousDevelopmentError(str(exc)) from exc
    branch_name = branch or propose_branch(
        supplied_task or (issue["title"] if issue else task_text),
        issue_number=issue_number,
    )
    prefix = workspace_prefix or _safe_prefix(
        f"{issue_number}-{task_text}" if issue_number is not None else task_text
    )
    worktree_path = settings.data_root / "worktrees" / prefix
    report_id = prefix
    report_path = settings.data_root / "autonomous_dev" / f"{report_id}-report.json"
    report: dict = {
        "report_id": report_id,
        "task": task_text,
        "source": source,
        "issue": issue,
        "requirements": requirements,
        "repo": str(repo),
        "base": base,
        "branch": branch_name,
        "worktree": str(worktree_path),
        "model": model or settings.ollama_model,
        "status": "running",
        "stage": "issue",
        "stages": [],
        "design_review": None,
        "agent": None,
        "tests": None,
        "review": None,
        "review_findings": None,
        "pr_proposal": None,
        "merge_decision": None,
        "approval_request": None,
        "safety": {
            "worktree_isolated": create_worktree,
            "existing_project_modified": False,
            "high_risk_requires_approval": True,
            "commit_push_pr_merge_without_approval": False,
            "paid_api": False,
        },
        "started_at": _utcnow(),
        "finished_at": None,
        "report_file": str(report_path),
    }
    design: dict = {}
    review: dict = {}
    agent_result: dict | None = None
    tests: dict | None = None
    proposal: dict | None = None

    def stage_record(name: str, status: str, *, duration_ms: int = 0, detail: dict | None = None) -> None:
        report["stages"].append(
            {
                "name": name,
                "status": status,
                "duration_ms": duration_ms,
                "detail": detail or {},
            }
        )
        report["stage"] = name

    def finish(status: str, *, detail: dict | None = None) -> dict:
        report["status"] = status
        report["finished_at"] = _utcnow()
        timings["total_ms"] = int((time.perf_counter() - started) * 1000)
        report["timings"] = timings
        report["approval_status"] = (report.get("approval_request") or {}).get("status")
        path = _save_report(settings, report_id, report)
        report["report_file"] = str(path)
        _append_log(settings, _summary(report))
        if detail:
            report["result_detail"] = detail
        return report

    if not create_worktree:
        report["status"] = "blocked"
        report["stage"] = "branch"
        report["merge_decision"] = {
            "allowed": False,
            "reasons": ["create_worktree=False では自律開発を実行しません"],
        }
        finish("blocked")
        return report

    try:
        stage_started = time.perf_counter()
        worktree = _create_worktree(
            repo, branch=branch_name, base=base, worktree_path=worktree_path
        )
        timings["branch_ms"] = int((time.perf_counter() - stage_started) * 1000)
        report["worktree_created"] = True
        stage_record("branch", "ok", duration_ms=timings["branch_ms"], detail=worktree)
    except AutonomousDevelopmentError as exc:
        report["merge_decision"] = {"allowed": False, "reasons": [str(exc)]}
        stage_record("branch", "blocked", detail={"error": str(exc)})
        finish("blocked", detail={"error": str(exc)})
        return report

    stage_started = time.perf_counter()
    try:
        design = _design_review(task_text, requirements_obj)
    except AutonomousDevelopmentError as exc:
        report["merge_decision"] = {"allowed": False, "reasons": [str(exc)]}
        stage_record("design", "blocked", detail={"error": str(exc)})
        finish("blocked", detail={"error": str(exc)})
        return report
    report["design_review"] = design
    timings["design_ms"] = int((time.perf_counter() - stage_started) * 1000)
    stage_record(
        "design",
        "ok",
        duration_ms=timings["design_ms"],
        detail={
            "decision": design.get("decision"),
            "requires_user_approval": bool(design.get("requires_user_approval")),
            "disagreements": len(design.get("disagreements") or []),
            "team_selected_roles": list(
                (design.get("team_selection") or {}).get("selected_role_keys") or []
            ),
            "team_risk": (
                (design.get("team_selection") or {}).get("risk") or {}
            ).get("level"),
        },
    )
    if design.get("requires_user_approval"):
        report["merge_decision"] = {
            "allowed": False,
            "reasons": ["設計レビューがユーザー承認を要求しています"],
        }
        finish("needs_approval", detail={"reason": "design_review_requires_user_approval"})
        return report

    stage_started = time.perf_counter()
    try:
        agent_result = _run_agent(
            settings,
            workspace=worktree_path,
            task=task_text,
            model=model,
            provider=provider,
            max_steps=max_steps,
            max_fixes=max_fixes,
            timeout_sec=timeout_sec,
        )
    except Exception as exc:
        stage_record("implement", "blocked", detail={"error": str(exc)})
        report["merge_decision"] = {"allowed": False, "reasons": [f"実装に失敗しました: {exc}"]}
        finish("blocked", detail={"error": str(exc)})
        return report
    report["agent"] = agent_result
    timings["implement_ms"] = int((time.perf_counter() - stage_started) * 1000)
    stage_record(
        "implement",
        "ok" if agent_result.get("status") == "completed" else "blocked",
        duration_ms=timings["implement_ms"],
        detail={
            "status": agent_result.get("status"),
            "steps": agent_result.get("steps", 0),
            "fixes": agent_result.get("fixes", 0),
            "files_changed": agent_result.get("files_changed", []),
        },
    )

    stage_started = time.perf_counter()
    try:
        tests = _run_tests(worktree_path, test_command)
    except AutonomousDevelopmentError as exc:
        tests = {
            "ok": False,
            "command": list(test_command or []),
            "returncode": None,
            "output": str(exc),
            "passed": 0,
            "failed": 0,
            "errors": 0,
            "duration_ms": 0,
        }
    report["tests"] = tests
    timings["test_ms"] = int((time.perf_counter() - stage_started) * 1000)
    stage_record(
        "test",
        "ok" if tests.get("ok") else "failed",
        duration_ms=tests.get("duration_ms") or timings["test_ms"],
        detail={
            "passed": tests.get("passed", 0),
            "failed": tests.get("failed", 0),
            "errors": tests.get("errors", 0),
            "command": tests.get("command"),
        },
    )

    stage_started = time.perf_counter()
    review = _code_review(worktree_path, agent_result, design)
    report["review"] = review
    report["review_findings"] = _review_findings(review)
    timings["review_ms"] = int((time.perf_counter() - stage_started) * 1000)
    stage_record(
        "review",
        "ok"
        if review.get("decision") in ("approve", "approve_with_comments")
        else "blocked",
        duration_ms=timings["review_ms"],
        detail={
            "decision": review.get("decision"),
            "requires_user_approval": bool(review.get("requires_user_approval")),
            "findings": report["review_findings"]["count"],
        },
    )

    try:
        proposal = build_pr_proposal(
            worktree_path,
            agent_result,
            base=base,
            branch=branch_name,
            review=review,
            design=design,
        )
        report["pr_proposal"] = {
            "title": proposal.get("title"),
            "branch": proposal.get("branch"),
            "base": proposal.get("base"),
            "body": proposal.get("body"),
            "commands": proposal.get("commands"),
            "executed": False,
            "requires_user_approval": True,
        }
        stage_record("pr_proposal", "ok", detail={"title": proposal.get("title")})
    except CodingReviewError as exc:
        proposal = None
        report["pr_proposal"] = {"error": str(exc), "executed": False}
        stage_record("pr_proposal", "blocked", detail={"error": str(exc)})

    merge_decision = _merge_decision(
        agent_result=agent_result,
        design=design,
        review=review,
        tests=tests,
        proposal=proposal,
    )
    report["merge_decision"] = merge_decision
    if not merge_decision["allowed"]:
        finish("blocked")
        return report

    payload = {
        "report_id": report_id,
        "repo": str(repo),
        "worktree": str(worktree_path),
        "branch": branch_name,
        "base": base,
        "title": str(proposal.get("title") or f"feat: {branch_name}")[:120],
        "pr_body": str(proposal.get("body") or "")[:20000],
        "files": "\n".join(str(item) for item in agent_result.get("files_changed") or [])[:8000],
        "merge_allowed": True,
        "tests_passed": int(tests.get("passed") or 0),
        "tests_failed": int(tests.get("failed") or 0),
        "review_decision": str(review.get("decision") or ""),
        "model": str(agent_result.get("model") or report.get("model") or "")[:100],
    }
    if request_approval:
        try:
            approval_request = _request_delivery_approval(
                settings, payload, session_hash=session_hash
            )
        except AutonomousDevelopmentError as exc:
            stage_record("approval", "blocked", detail={"error": str(exc)})
            finish("blocked", detail={"error": str(exc)})
            return report
        report["approval_request"] = approval_request
        stage_record(
            "approval",
            "awaiting",
            detail={
                "operation_id": approval_request.get("operation_id"),
                "risk": approval_request.get("risk"),
            },
        )
        return finish("awaiting_approval")

    stage_record("approval", "skipped", detail={"request_approval": False})
    return finish("completed")


class SubprocessDeliveryAdapter:
    """承認後の高リスク配信を実行する標準アダプタ。"""

    def __init__(self, *, command_timeout: int = 300, ci_timeout_sec: float = 600.0, ci_interval_sec: float = 10.0):
        self.command_timeout = command_timeout
        self.ci_timeout_sec = ci_timeout_sec
        self.ci_interval_sec = ci_interval_sec

    def commit_all(self, *, repo: str, worktree: str, branch: str, base: str, title: str) -> dict:
        root = Path(worktree)
        add = _run_command(["git", "add", "-A"], cwd=root, timeout=self.command_timeout)
        if not add["ok"]:
            return {"ok": False, "step": "commit", "error": add["output"]}
        commit = _run_command(
            ["git", "commit", "-m", title], cwd=root, timeout=self.command_timeout
        )
        return {
            "ok": commit["ok"],
            "step": "commit",
            "command": commit["command"],
            "returncode": commit["returncode"],
            "output": commit["output"],
        }

    def push(self, *, repo: str, worktree: str, branch: str, base: str, title: str) -> dict:
        result = _run_command(
            ["git", "push", "-u", "origin", branch],
            cwd=Path(worktree),
            timeout=self.command_timeout,
        )
        return {
            "ok": result["ok"],
            "step": "push",
            "command": result["command"],
            "returncode": result["returncode"],
            "output": result["output"],
        }

    def create_pr(self, *, repo: str, worktree: str, branch: str, base: str, title: str, body: str) -> dict:
        result = _run_command(
            [
                "gh",
                "pr",
                "create",
                "--base",
                base,
                "--head",
                branch,
                "--title",
                title,
                "--body",
                body,
            ],
            cwd=Path(worktree),
            timeout=self.command_timeout,
        )
        url = ""
        if result["ok"]:
            for line in result["output"].splitlines():
                if line.strip().startswith("http"):
                    url = line.strip()
                    break
        return {
            "ok": result["ok"],
            "step": "pull_request",
            "command": result["command"],
            "returncode": result["returncode"],
            "output": result["output"],
            "url": url,
        }

    def wait_ci(self, *, repo: str, worktree: str, branch: str, base: str, title: str) -> dict:
        deadline = time.time() + self.ci_timeout_sec
        last = ""
        while time.time() < deadline:
            result = _run_command(
                [
                    "gh",
                    "pr",
                    "view",
                    branch,
                    "--json",
                    "number,url,statusCheckRollup",
                ],
                cwd=Path(worktree),
                timeout=self.command_timeout,
            )
            if result["ok"]:
                last = result["output"]
                try:
                    data = json.loads(result["output"])
                except json.JSONDecodeError:
                    data = {}
                checks = data.get("statusCheckRollup") or []
                failed = [
                    item
                    for item in checks
                    if str(item.get("conclusion") or "").upper()
                    in ("FAILURE", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED")
                ]
                if failed:
                    return {
                        "ok": False,
                        "step": "ci",
                        "status": "failed",
                        "checks": checks,
                        "output": _clip(result["output"]),
                    }
                if checks and all(
                    str(item.get("status") or "").upper() == "COMPLETED"
                    and str(item.get("conclusion") or "").upper()
                    in ("SUCCESS", "NEUTRAL", "SKIPPED")
                    for item in checks
                ):
                    return {
                        "ok": True,
                        "step": "ci",
                        "status": "success",
                        "checks": checks,
                        "output": _clip(result["output"]),
                    }
            time.sleep(self.ci_interval_sec)
        return {
            "ok": False,
            "step": "ci",
            "status": "timeout",
            "output": _clip(last),
        }

    def merge(self, *, repo: str, worktree: str, branch: str, base: str, title: str) -> dict:
        result = _run_command(
            ["gh", "pr", "merge", branch, "--squash", "--delete-branch"],
            cwd=Path(worktree),
            timeout=self.command_timeout,
        )
        return {
            "ok": result["ok"],
            "step": "merge",
            "command": result["command"],
            "returncode": result["returncode"],
            "output": result["output"],
        }


def approve_delivery_request(
    settings: Settings,
    operation_id: str,
    *,
    confirm_phrase_value: str,
    session_hash: str = DEFAULT_SESSION_HASH,
    reauthenticated: bool = True,
) -> dict:
    """Approval Center / ユーザー操作として high リスク承認を行う。"""
    if not reauthenticated:
        raise ApprovalRequiredError("Highリスク操作は再認証が必要です")
    store = GuiWriteStore(settings.data_root / "gui_operations.db")
    operation = store.get(operation_id, session_hash)
    if operation is None or operation.kind != DELIVERY_KIND:
        raise AutonomousDevelopmentError("承認対象の操作が見つかりません")
    flow = ApprovalFlow(settings, store=store, dry_run=True)
    try:
        approved, token = flow.approve(
            operation_id,
            session_hash,
            operation.payload_hash,
            confirm_phrase_value=confirm_phrase_value,
            reauthenticated=True,
            request_id=f"approve-{operation_id}",
        )
    except (ApprovalError, WriteError, ValueError) as exc:
        raise ApprovalRequiredError(f"承認できません: {exc}", {"operation_id": operation_id}) from exc
    return {"operation": approved, "approval_token": token, "session_hash": session_hash}


def _adapter_step(adapter, name: str, **kwargs) -> dict:
    method = getattr(adapter, name, None)
    if method is None:
        return {"ok": True, "step": name, "skipped": True, "reason": "adapter does not implement step"}
    result = method(**kwargs)
    if not isinstance(result, dict):
        return {"ok": bool(result), "step": name}
    result.setdefault("step", name)
    return result


def execute_high_risk_delivery(
    settings: Settings,
    operation_id: str,
    approval_token: str,
    *,
    session_hash: str = DEFAULT_SESSION_HASH,
    adapter=None,
) -> dict:
    """承認済みの high リスク操作を実行する。commit/push/PR/CI/merge は条件付き。"""
    store = GuiWriteStore(settings.data_root / "gui_operations.db")
    operation = store.get(operation_id, session_hash)
    if operation is None or operation.kind != DELIVERY_KIND:
        raise ApprovalRequiredError("承認された高リスク操作が見つかりません", {"operation_id": operation_id})
    if operation.status != "APPROVED":
        raise ApprovalRequiredError(
            f"高リスク操作は APPROVED ではありません: {operation.status}",
            {"operation_id": operation_id, "status": operation.status},
        )
    if not store.claim_execution(
        operation_id, session_hash, operation.payload_hash, approval_token
    ):
        raise ApprovalRequiredError(
            "承認トークンが無効、期限切れ、または既に使用されています",
            {"operation_id": operation_id, "status": operation.status},
        )
    adapter = adapter or SubprocessDeliveryAdapter()
    payload = operation.payload
    common = {
        "repo": payload["repo"],
        "worktree": payload["worktree"],
        "branch": payload["branch"],
        "base": payload["base"],
        "title": payload["title"],
    }
    steps: list[dict] = []
    result: dict = {
        "operation_id": operation_id,
        "report_id": payload.get("report_id"),
        "branch": payload.get("branch"),
        "base": payload.get("base"),
        "merge_allowed": bool(payload.get("merge_allowed")),
        "merge_executed": False,
        "steps": steps,
        "safety": {
            "approved_high_risk": True,
            "approval_token_consumed": True,
            "merge_conditional": True,
        },
    }
    error: str | None = None
    try:
        for name in ("commit_all", "push", "create_pr"):
            kwargs = dict(common)
            if name == "create_pr":
                kwargs["body"] = payload.get("pr_body") or ""
            step = _adapter_step(adapter, name, **kwargs)
            steps.append(step)
            if not step.get("ok", False):
                error = f"{name} failed"
                break
        if error is None:
            ci_step = _adapter_step(adapter, "wait_ci", **common)
            steps.append(ci_step)
            ci_ok = bool(ci_step.get("ok"))
            if not ci_ok:
                error = f"CI failed: {ci_step.get('status') or ci_step.get('error') or 'unknown'}"
            elif bool(payload.get("merge_allowed")):
                merge_step = _adapter_step(adapter, "merge", **common)
                steps.append(merge_step)
                result["merge_executed"] = bool(merge_step.get("ok"))
                if not merge_step.get("ok"):
                    error = "merge failed"
            else:
                steps.append(
                    {
                        "ok": True,
                        "step": "merge",
                        "skipped": True,
                        "reason": "merge_allowed=false",
                    }
                )
        success = error is None
        result["status"] = (
            "merged"
            if success and result["merge_executed"]
            else ("pr_ready" if success else "failed")
        )
        result["error"] = error
        store.finish_execution(
            operation_id,
            session_hash,
            success=success,
            result=result,
            error=error,
        )
    except Exception as exc:
        error = str(exc)
        result["status"] = "failed"
        result["error"] = error
        try:
            store.finish_execution(
                operation_id,
                session_hash,
                success=False,
                result=result,
                error=error,
            )
        except Exception:
            pass
        return result
    return result
