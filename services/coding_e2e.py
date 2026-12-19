"""自然言語から Coding Agent E2E を実行する。

TODO / 筋トレ管理 Web アプリを自然言語で要求し、要件定義、Web App Generator による生成、
Local Coding Agent によるテスト確認・修正、backend/frontend テスト、
loopback でのローカル起動と CRUD smoke test までを検証する。
既存プロジェクトは上書きせず、専用ワークスペースだけを使う。
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

from agents.agent_company import DesignError, build_design_review
from agents.local_coding_agent import (
    CodingAgentRunError,
    LocalCodingAgent,
    resolve_workspace,
)
from core.coding_requirements import RequirementError, analyze_requirements
from core.coding_review import CodingReviewError, review_coding_result
from core.config import Settings
from core.llm import LLMProvider, provider_from_settings
from services.web_app_generator import WebAppError, generate_web_app

DEFAULT_TASK = "TODO管理Webアプリを作って"
DEFAULT_WORKSPACE = "coding-e2e-todo"
FITNESS_DEFAULT_TASK = "React + FastAPI + SQLiteで筋トレ管理Webアプリを作って"
FITNESS_DEFAULT_WORKSPACE = "coding-e2e-fitness"
FITNESS_TITLE = "筋トレ管理"
MAX_OUTPUT = 4000


class CodingE2EError(Exception):
    """E2E の前提・実行エラー。"""


def _clip(text: str) -> str:
    return text if len(text) <= MAX_OUTPUT else text[:MAX_OUTPUT] + "\n…（省略）"


def _run_command(
    command: list[str],
    *,
    cwd: Path | None = None,
    env: dict | None = None,
    timeout: int = 300,
) -> dict:
    try:
        completed = subprocess.run(
            command,
            cwd=str(cwd) if cwd else None,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        return {
            "command": command,
            "returncode": 127,
            "output": _clip(str(exc)),
        }
    output = ((completed.stdout or "") + (completed.stderr or "")).strip()
    return {
        "command": command,
        "returncode": completed.returncode,
        "output": _clip(output),
    }


def _must_run(command: list[str], *, cwd: Path, timeout: int = 300) -> dict:
    result = _run_command(command, cwd=cwd, timeout=timeout)
    if result["returncode"] != 0:
        raise CodingE2EError(
            f"コマンド失敗 ({result['returncode']}): {' '.join(command)}\n{result['output']}"
        )
    return result


def _prepare_backend(workspace: Path, *, install: bool) -> Path:
    backend = workspace / "backend"
    python = backend / ".venv" / "bin" / "python"
    if not python.exists():
        if not install:
            return Path(sys.executable)
        _must_run([sys.executable, "-m", "venv", str(backend / ".venv")], cwd=backend)
    if install:
        _must_run(
            [str(python), "-m", "pip", "install", "-q", "-r", "requirements-dev.txt"],
            cwd=backend,
            timeout=600,
        )
    return python


def _prepare_frontend(workspace: Path, *, install: bool) -> Path | None:
    frontend = workspace / "frontend"
    if not install:
        return None
    if not (frontend / "node_modules").exists():
        _must_run(["npm", "install"], cwd=frontend, timeout=600)
    return frontend


def _run_backend_tests(python: Path, backend: Path) -> dict:
    result = _run_command([str(python), "-m", "pytest", "-q"], cwd=backend, timeout=300)
    return {
        "command": result["command"],
        "returncode": result["returncode"],
        "ok": result["returncode"] == 0,
        "output": result["output"],
    }


def _run_frontend_tests(frontend: Path | None) -> dict:
    if frontend is None:
        return {"ok": False, "skipped": True, "output": "frontend test skipped"}
    result = _run_command(["npm", "test"], cwd=frontend, timeout=300)
    return {
        "command": result["command"],
        "returncode": result["returncode"],
        "ok": result["returncode"] == 0,
        "output": result["output"],
    }


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _http_json(url: str, *, method: str = "GET", payload: dict | None = None):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(request, timeout=5) as response:
        body = response.read().decode("utf-8")
        return response.status, json.loads(body) if body else None


def _wait_for(url: str, timeout: float) -> None:
    deadline = time.time() + timeout
    last_error: Exception | None = None
    while time.time() < deadline:
        try:
            status, _ = _http_json(url)
            if status == 200:
                return
        except (urllib.error.URLError, TimeoutError) as exc:
            last_error = exc
        time.sleep(0.25)
    raise CodingE2EError(f"ローカルサーバーが起動しません: {url}: {last_error}")


def _run_local_smoke(python: Path, backend: Path, timeout: float = 30.0) -> dict:
    port = _free_port()
    db_path = backend / "data" / "coding-e2e-smoke.db"
    if db_path.exists():
        db_path.unlink()
    env = dict(os.environ, TODO_DB_PATH=str(db_path))
    server = subprocess.Popen(
        [
            str(python),
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        cwd=str(backend),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    checks: list[dict] = []
    try:
        _wait_for(f"{base}/healthz", timeout)
        checks.append({"name": "healthz", "ok": True})
        status, created = _http_json(
            f"{base}/api/todos", method="POST", payload={"title": "e2e task"}
        )
        checks.append(
            {
                "name": "create",
                "ok": status in (200, 201) and created.get("title") == "e2e task",
            }
        )
        _, listed = _http_json(f"{base}/api/todos")
        checks.append(
            {
                "name": "list",
                "ok": any(item.get("id") == created.get("id") for item in listed),
            }
        )
        status, updated = _http_json(
            f"{base}/api/todos/{created['id']}",
            method="PATCH",
            payload={"completed": True},
        )
        checks.append(
            {"name": "update", "ok": status == 200 and updated.get("completed") is True}
        )
        status, _ = _http_json(
            f"{base}/api/todos/{created['id']}", method="DELETE"
        )
        checks.append({"name": "delete", "ok": status == 204})
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)
    return {
        "url": base,
        "host": "127.0.0.1",
        "port": port,
        "checks": checks,
        "ok": all(check["ok"] for check in checks),
    }


def _auto_fix_summary(
    agent: dict | None, *, enabled: bool, max_fixes: int = 3
) -> dict:
    data = agent or {}
    tests = [item for item in data.get("tests") or [] if isinstance(item, dict)]
    outcomes = [str(item.get("outcome") or "") for item in tests]
    failure_indices = [
        index for index, outcome in enumerate(outcomes) if outcome in ("failed", "error")
    ]
    failure_detected = bool(failure_indices or int(data.get("fixes") or 0) > 0)
    retests = len(outcomes[failure_indices[0] + 1 :]) if failure_indices else 0
    tool_calls = [item for item in data.get("tool_calls") or [] if isinstance(item, dict)]
    error_retrieved = any(
        str((call.get("output") or {}).get("output") or "").strip()
        for call in tool_calls
        if call.get("tool") == "run_tests" and isinstance(call.get("output"), dict)
        and call.get("output", {}).get("returncode") not in (0, None)
    ) or any(
        item.get("returncode") not in (None, 0)
        for item in tests
        if item.get("outcome") in ("failed", "error")
    )
    fixed = int(
        failure_detected
        and bool(outcomes)
        and outcomes[-1] == "passed"
        and str(data.get("status") or "") == "completed"
    )
    unfixed = int(failure_detected and not fixed)
    return {
        "enabled": bool(enabled),
        "max_fixes": max_fixes if enabled else 0,
        "status": str(data.get("status") or ("skipped" if not enabled else "unknown")),
        "fixes": int(data.get("fixes") or 0),
        "failure_detected": bool(enabled and failure_detected),
        "error_retrieved": bool(enabled and failure_detected and error_retrieved),
        "fix_applied": bool(enabled and data.get("files_changed")),
        "retest_count": int(retests if enabled else 0),
        "fixed_count": int(fixed if enabled else 0),
        "unfixed_count": int(unfixed if enabled else 0),
        "duplicate_calls_prevented": int(data.get("duplicate_calls") or 0),
        "workspace_only": True,
        "safety_rules_relaxed": False,
    }


def _run_agent(
    settings: Settings,
    *,
    workspace: Path,
    backend: Path,
    python: Path,
    task: str,
    provider: LLMProvider | None,
    model: str,
    timeout_sec: float,
    app_label: str = "TODO",
) -> dict:
    run_provider = provider or provider_from_settings(settings)
    agent = LocalCodingAgent(
        run_provider,
        model=model,
        workspace=workspace,
        log_file=settings.data_root / "logs" / "coding_agent.jsonl",
        max_steps=8,
        max_fixes=3,
        timeout_sec=timeout_sec,
        python_executable=python,
    )
    prompt = (
        f"元の要件: {task}\n"
        f"生成済み {app_label} アプリの backend（{backend}）で pytest を実行し、"
        "失敗があれば最小修正で通してください。変更が不要なら変更しないでください。"
    )
    try:
        result = agent.run(prompt)
    except CodingAgentRunError as exc:
        return {"status": "error", "errors": [str(exc)]}
    return result.to_dict()


def run_todo_webapp_e2e(
    settings: Settings,
    *,
    task: str = DEFAULT_TASK,
    workspace_name: str | None = DEFAULT_WORKSPACE,
    provider: LLMProvider | None = None,
    model: str | None = None,
    install: bool = True,
    run_frontend: bool = True,
    run_agent: bool = True,
    run_local: bool = True,
    timeout_sec: float = 120.0,
) -> dict:
    if not task.strip():
        raise CodingE2EError("タスクが空です")
    try:
        requirements = analyze_requirements(task)
    except RequirementError as exc:
        raise CodingE2EError(str(exc)) from exc

    try:
        workspace = resolve_workspace(
            settings.data_root / "workspace", workspace_name, task
        )
    except CodingAgentRunError as exc:
        raise CodingE2EError(str(exc)) from exc
    if any(workspace.iterdir()):
        raise CodingE2EError(
            f"既存ワークスペースは変更しません: {workspace}（新しい --workspace を指定してください）"
        )
    try:
        generated = generate_web_app(workspace, task, title="TODO")
    except WebAppError as exc:
        raise CodingE2EError(str(exc)) from exc

    backend = workspace / "backend"
    checks: list[dict] = [
        {"name": "requirements", "ok": bool(requirements.goal)},
        {"name": "generate", "ok": len(generated.files) > 0},
    ]
    report: dict = {
        "task": task,
        "requirements": requirements.to_dict(),
        "workspace": str(workspace),
        "generated": generated.to_dict(),
        "backend": {},
        "frontend": {},
        "agent": None,
        "auto_fix": _auto_fix_summary(None, enabled=run_agent),
        "local": None,
        "checks": checks,
        "safety": {
            "workspace_isolated": True,
            "existing_project_modified": False,
            "commit_push_pr": False,
            "local_bind": "127.0.0.1",
        },
    }

    try:
        python = _prepare_backend(workspace, install=install)
        frontend_path = _prepare_frontend(workspace, install=install) if run_frontend else None
    except CodingE2EError as exc:
        report["status"] = "failed"
        report["error"] = str(exc)
        return report
    if not python.exists():
        report["status"] = "failed"
        report["error"] = f"backend Python が見つかりません: {python}"
        return report

    if run_agent:
        report["agent"] = _run_agent(
            settings,
            workspace=backend,
            backend=backend,
            python=python,
            task=task,
            provider=provider,
            model=model or settings.ollama_model,
            timeout_sec=timeout_sec,
        )
        checks.append(
            {"name": "coding_agent", "ok": report["agent"].get("status") == "completed"}
        )
    else:
        checks.append({"name": "coding_agent", "ok": True, "skipped": True})
    report["auto_fix"] = _auto_fix_summary(report["agent"], enabled=run_agent)

    backend_tests = _run_backend_tests(python, backend)
    report["backend"] = {"tests": backend_tests}
    checks.append({"name": "backend_tests", "ok": backend_tests["ok"]})

    if run_frontend:
        frontend_tests = _run_frontend_tests(frontend_path)
    else:
        frontend_tests = {"ok": True, "skipped": True, "output": "skipped"}
    report["frontend"] = {"tests": frontend_tests}
    checks.append({"name": "frontend_tests", "ok": frontend_tests["ok"]})

    if run_local and backend_tests["ok"]:
        try:
            local = _run_local_smoke(python, backend)
        except CodingE2EError as exc:
            local = {"ok": False, "checks": [], "error": str(exc)}
        report["local"] = local
        checks.append({"name": "local_start", "ok": bool(local.get("ok"))})
    elif run_local:
        report["local"] = {"ok": False, "skipped": True, "reason": "backend tests failed"}
        checks.append({"name": "local_start", "ok": False})

    report["status"] = "completed" if all(item["ok"] for item in checks) else "failed"
    return report

def _run_frontend_build(frontend: Path | None) -> dict:
    if frontend is None:
        return {"ok": False, "skipped": True, "output": "frontend build skipped"}
    result = _run_command(["npm", "run", "build"], cwd=frontend, timeout=300)
    return {
        "command": result["command"],
        "returncode": result["returncode"],
        "ok": result["returncode"] == 0,
        "output": result["output"],
    }


def _run_fitness_local_smoke(python: Path, backend: Path, timeout: float = 30.0) -> dict:
    port = _free_port()
    db_path = backend / "data" / "coding-e2e-fitness-smoke.db"
    if db_path.exists():
        db_path.unlink()
    env = dict(os.environ, FITNESS_DB_PATH=str(db_path))
    server = subprocess.Popen(
        [
            str(python),
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        cwd=str(backend),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    checks: list[dict] = []
    try:
        _wait_for(f"{base}/healthz", timeout)
        checks.append({"name": "healthz", "ok": True})
        status, created = _http_json(
            f"{base}/api/workouts",
            method="POST",
            payload={
                "exercise": "スクワット",
                "weight_kg": 60.0,
                "sets": 3,
                "reps": 10,
                "performed_on": "2026-01-02",
                "notes": "e2e",
            },
        )
        checks.append(
            {
                "name": "create",
                "ok": status in (200, 201)
                and created.get("exercise") == "スクワット"
                and created.get("sets") == 3,
            }
        )
        _, listed = _http_json(f"{base}/api/workouts")
        checks.append(
            {
                "name": "list",
                "ok": any(item.get("id") == created.get("id") for item in listed),
            }
        )
        status, updated = _http_json(
            f"{base}/api/workouts/{created['id']}",
            method="PATCH",
            payload={"weight_kg": 65.0, "reps": 8},
        )
        checks.append(
            {
                "name": "update",
                "ok": status == 200
                and updated.get("weight_kg") == 65.0
                and updated.get("reps") == 8,
            }
        )
        status, _ = _http_json(
            f"{base}/api/workouts/{created['id']}", method="DELETE"
        )
        checks.append({"name": "delete", "ok": status == 204})
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)
    return {
        "url": base,
        "host": "127.0.0.1",
        "port": port,
        "checks": checks,
        "ok": all(check["ok"] for check in checks),
    }


def _check_docker_compose(
    workspace: Path, *, title: str, timeout: float = 120.0
) -> dict:
    availability = _run_command(["docker", "info"], timeout=30)
    if availability["returncode"] != 0:
        return {
            "ok": False,
            "skipped": True,
            "reason": "docker daemon is not available",
            "output": availability["output"],
        }
    up = _run_command(
        ["docker", "compose", "up", "--build", "-d"], cwd=workspace, timeout=600
    )
    if up["returncode"] != 0:
        return {
            "ok": False,
            "skipped": False,
            "command": up["command"],
            "returncode": up["returncode"],
            "output": up["output"],
            "checks": [],
        }
    checks: list[dict] = []
    down: dict = {}
    try:
        _wait_for("http://127.0.0.1:8000/healthz", timeout)
        checks.append({"name": "docker_healthz", "ok": True})
        with urllib.request.urlopen("http://127.0.0.1:5173/", timeout=10) as response:
            html = response.read().decode("utf-8")
        checks.append(
            {"name": "docker_frontend", "ok": f"<title>{title}</title>" in html}
        )
    except (CodingE2EError, urllib.error.URLError, TimeoutError, OSError) as exc:
        checks.append(
            {"name": "docker_compose_smoke", "ok": False, "error": str(exc)}
        )
    finally:
        down = _run_command(
            ["docker", "compose", "down", "-v"], cwd=workspace, timeout=180
        )
    return {
        "ok": all(check["ok"] for check in checks),
        "skipped": False,
        "checks": checks,
        "up": up,
        "down": down,
    }


def _fitness_workflow(
    *,
    task: str,
    requirements: dict,
    design: dict,
    generated: dict,
    agent: dict | None,
    code_review: dict,
    backend: dict,
    frontend: dict,
    local: dict | None,
    docker: dict | None,
    checks: list[dict],
) -> dict:
    opinions = {item.get("role"): item for item in design.get("opinions") or []}
    check_map = {item["name"]: bool(item["ok"]) for item in checks}
    security = opinions.get("security_engineer") or {}
    cto = opinions.get("cto") or {}
    pm = opinions.get("product_manager") or {}
    engineer = opinions.get("software_engineer") or {}
    qa = opinions.get("qa_engineer") or {}
    devops = opinions.get("devops_engineer") or {}
    ceo = opinions.get("ceo") or {}

    qa_ok = all(
        check_map.get(name, False)
        for name in ("backend_tests", "frontend_tests", "frontend_build", "local_start")
    )
    devops_ok = check_map.get("docker_compose", False)
    engineer_ok = check_map.get("generate", False) and check_map.get("coding_agent", False)
    ceo_ok = all(item["ok"] for item in checks)
    stages = {
        "product_manager": {
            "role": "product_manager",
            "role_name": "プロダクトマネージャー",
            "status": "ok",
            "goal": requirements.get("goal", ""),
            "acceptance_criteria": requirements.get("acceptance_criteria", []),
            "design_recommendation": pm.get("recommendation"),
            "design_concerns": pm.get("concerns", []),
        },
        "cto": {
            "role": "cto",
            "role_name": "CTO",
            "status": "ok",
            "decision": design.get("decision"),
            "decision_label": design.get("decision_label"),
            "summary": design.get("summary"),
            "recommendation": cto.get("recommendation"),
            "concerns": cto.get("concerns", []),
        },
        "security_engineer": {
            "role": "security_engineer",
            "role_name": "セキュリティエンジニア",
            "status": "approval_required"
            if design.get("requires_user_approval")
            else "reviewed",
            "risk": security.get("risk"),
            "recommendation": security.get("recommendation"),
            "concerns": security.get("concerns", []),
            "requires_user_approval": bool(design.get("requires_user_approval")),
        },
        "software_engineer": {
            "role": "software_engineer",
            "role_name": "ソフトウェアエンジニア",
            "status": "ok" if engineer_ok else "blocked",
            "generated_kind": generated.get("kind"),
            "generated_files": generated.get("files", []),
            "agent_status": (agent or {}).get("status", "skipped"),
            "agent_steps": (agent or {}).get("steps", 0),
            "agent_fixes": (agent or {}).get("fixes", 0),
            "design_recommendation": engineer.get("recommendation"),
            "design_concerns": engineer.get("concerns", []),
        },
        "qa_engineer": {
            "role": "qa_engineer",
            "role_name": "QAエンジニア",
            "status": "ok" if qa_ok else "blocked",
            "backend_tests": backend.get("tests", {}),
            "frontend_tests": frontend.get("tests", {}),
            "frontend_build": frontend.get("build", {}),
            "local_smoke": local or {},
            "design_recommendation": qa.get("recommendation"),
            "design_concerns": qa.get("concerns", []),
        },
        "devops_engineer": {
            "role": "devops_engineer",
            "role_name": "DevOpsエンジニア",
            "status": "ok" if devops_ok else "blocked",
            "docker_compose": docker or {},
            "start_command": "docker compose up --build",
            "design_recommendation": devops.get("recommendation"),
            "design_concerns": devops.get("concerns", []),
        },
        "ceo": {
            "role": "ceo",
            "role_name": "CEO",
            "status": "ok" if ceo_ok else "blocked",
            "decision": "approve" if ceo_ok else "blocked",
            "all_checks_passed": ceo_ok,
            "summary": "全工程の検証が成功しました" if ceo_ok else "未完了の工程があります",
            "design_recommendation": ceo.get("recommendation"),
        },
    }
    return {
        "task": task,
        "generated_at": datetime.now(UTC).isoformat(),
        "design_review": design,
        "code_review": code_review,
        "stages": stages,
        "checks": list(checks),
        "verification": {
            "method": "deterministic-rules-and-e2e",
            "independent_verification": False,
            "note": design.get("verification", {}).get("note", ""),
        },
        "safety": {
            "workspace_isolated": True,
            "existing_project_modified": False,
            "commit_push_pr": False,
            "local_bind": "127.0.0.1",
        },
    }


def run_fitness_webapp_e2e(
    settings: Settings,
    *,
    task: str = FITNESS_DEFAULT_TASK,
    workspace_name: str | None = FITNESS_DEFAULT_WORKSPACE,
    provider: LLMProvider | None = None,
    model: str | None = None,
    install: bool = True,
    run_frontend: bool = True,
    run_agent: bool = True,
    run_local: bool = True,
    run_docker: bool = True,
    timeout_sec: float = 120.0,
    docker_timeout: float = 120.0,
) -> dict:
    if not task.strip():
        raise CodingE2EError("タスクが空です")
    try:
        requirements = analyze_requirements(task)
    except RequirementError as exc:
        raise CodingE2EError(str(exc)) from exc
    try:
        workspace = resolve_workspace(
            settings.data_root / "workspace", workspace_name, task
        )
    except CodingAgentRunError as exc:
        raise CodingE2EError(str(exc)) from exc
    if any(workspace.iterdir()):
        raise CodingE2EError(
            f"既存ワークスペースは変更しません: {workspace}（新しい --workspace を指定してください）"
        )
    try:
        generated = generate_web_app(workspace, task, title=FITNESS_TITLE)
    except WebAppError as exc:
        raise CodingE2EError(str(exc)) from exc
    try:
        design = build_design_review(
            task, requirements=requirements
        ).to_dict()
    except DesignError as exc:
        raise CodingE2EError(str(exc)) from exc

    backend = workspace / "backend"
    checks: list[dict] = [
        {"name": "requirements", "ok": bool(requirements.goal)},
        {"name": "generate", "ok": len(generated.files) > 0},
        {
            "name": "design_review",
            "ok": bool(design.get("opinions")) and bool(design.get("decision")),
        },
    ]
    report: dict = {
        "kind": "fitness",
        "task": task,
        "requirements": requirements.to_dict(),
        "workspace": str(workspace),
        "generated": generated.to_dict(),
        "design_review": design,
        "code_review": None,
        "workflow": None,
        "review_file": None,
        "backend": {},
        "frontend": {},
        "agent": None,
        "auto_fix": _auto_fix_summary(None, enabled=run_agent),
        "local": None,
        "docker": None,
        "checks": checks,
        "safety": {
            "workspace_isolated": True,
            "existing_project_modified": False,
            "commit_push_pr": False,
            "local_bind": "127.0.0.1",
        },
    }

    try:
        python = _prepare_backend(workspace, install=install)
        frontend_path = (
            _prepare_frontend(workspace, install=install) if run_frontend else None
        )
    except CodingE2EError as exc:
        report["status"] = "failed"
        report["error"] = str(exc)
        return report
    if not python.exists():
        report["status"] = "failed"
        report["error"] = f"backend Python が見つかりません: {python}"
        return report

    if run_agent:
        report["agent"] = _run_agent(
            settings,
            workspace=backend,
            backend=backend,
            python=python,
            task=task,
            provider=provider,
            model=model or settings.ollama_model,
            timeout_sec=timeout_sec,
            app_label="筋トレ管理",
        )
        checks.append(
            {"name": "coding_agent", "ok": report["agent"].get("status") == "completed"}
        )
    else:
        checks.append({"name": "coding_agent", "ok": True, "skipped": True})
    report["auto_fix"] = _auto_fix_summary(report["agent"], enabled=run_agent)

    backend_tests = _run_backend_tests(python, backend)
    report["backend"] = {"tests": backend_tests}
    checks.append({"name": "backend_tests", "ok": backend_tests["ok"]})

    if run_frontend:
        frontend_tests = _run_frontend_tests(frontend_path)
        frontend_build = _run_frontend_build(frontend_path)
    else:
        frontend_tests = {"ok": True, "skipped": True, "output": "skipped"}
        frontend_build = {"ok": True, "skipped": True, "output": "skipped"}
    report["frontend"] = {"tests": frontend_tests, "build": frontend_build}
    checks.append({"name": "frontend_tests", "ok": frontend_tests["ok"]})
    checks.append({"name": "frontend_build", "ok": frontend_build["ok"]})

    if run_local and backend_tests["ok"]:
        try:
            local = _run_fitness_local_smoke(python, backend)
        except CodingE2EError as exc:
            local = {"ok": False, "checks": [], "error": str(exc)}
        report["local"] = local
        checks.append({"name": "local_start", "ok": bool(local.get("ok"))})
    elif run_local:
        report["local"] = {
            "ok": False,
            "skipped": True,
            "reason": "backend tests failed",
        }
        checks.append({"name": "local_start", "ok": False})
    else:
        checks.append({"name": "local_start", "ok": True, "skipped": True})

    if run_docker and backend_tests["ok"] and frontend_build["ok"]:
        docker = _check_docker_compose(
            workspace, title=FITNESS_TITLE, timeout=docker_timeout
        )
        report["docker"] = docker
        checks.append({"name": "docker_compose", "ok": bool(docker.get("ok"))})
    elif run_docker:
        report["docker"] = {
            "ok": False,
            "skipped": True,
            "reason": "backend tests or frontend build failed",
        }
        checks.append({"name": "docker_compose", "ok": False})
    else:
        report["docker"] = {"ok": True, "skipped": True, "reason": "skipped"}
        checks.append({"name": "docker_compose", "ok": True, "skipped": True})

    try:
        code_review = review_coding_result(
            backend, report["agent"] or {}, design=design
        )
    except CodingReviewError as exc:
        code_review = {
            "decision": "error",
            "decision_label": "レビューエラー",
            "requires_user_approval": True,
            "summary": str(exc),
        }
    report["code_review"] = code_review
    checks.append(
        {"name": "code_review", "ok": code_review.get("decision") != "error"}
    )

    workflow = _fitness_workflow(
        task=task,
        requirements=report["requirements"],
        design=design,
        generated=report["generated"],
        agent=report["agent"],
        code_review=code_review,
        backend=report["backend"],
        frontend=report["frontend"],
        local=report["local"],
        docker=report["docker"],
        checks=checks,
    )
    review_path = workspace / "reviews" / "multi_agent_workflow.json"
    saved = False
    try:
        review_path.parent.mkdir(parents=True, exist_ok=True)
        review_path.write_text(
            json.dumps(workflow, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        saved = review_path.is_file()
    except OSError as exc:
        report["review_error"] = str(exc)
    report["workflow"] = workflow
    if saved:
        report["review_file"] = str(review_path)
    checks.append({"name": "review_saved", "ok": saved})

    report["status"] = (
        "completed" if all(item["ok"] for item in checks) else "failed"
    )
    return report
