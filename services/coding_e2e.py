"""自然言語から Coding Agent E2E を実行する。

TODO Web アプリを自然言語で要求し、要件定義、Web App Generator による生成、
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
from pathlib import Path

from agents.local_coding_agent import (
    CodingAgentRunError,
    LocalCodingAgent,
    resolve_workspace,
)
from core.coding_requirements import RequirementError, analyze_requirements
from core.config import Settings
from core.llm import LLMProvider, provider_from_settings
from services.web_app_generator import WebAppError, generate_web_app

DEFAULT_TASK = "TODO管理Webアプリを作って"
DEFAULT_WORKSPACE = "coding-e2e-todo"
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
) -> dict:
    run_provider = provider or provider_from_settings(settings)
    agent = LocalCodingAgent(
        run_provider,
        model=model,
        workspace=workspace,
        log_file=settings.data_root / "logs" / "coding_agent.jsonl",
        max_steps=8,
        max_fixes=2,
        timeout_sec=timeout_sec,
        python_executable=python,
    )
    prompt = (
        f"元の要件: {task}\n"
        f"生成済み TODO アプリの backend（{backend}）で pytest を実行し、"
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
