#!/usr/bin/env python3
"""Web App Generator のローカル E2E 検証。

生成 → 上書き防止 → ワークスペース外拒否 → backend テスト → frontend テスト/ビルド
→ FastAPI 起動と SQLite CRUD → 任意で Docker Compose 起動までを確認する。
外部公開はせず、すべて loopback で実行する。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agents.local_coding_agent import CodingAgentRunError, resolve_workspace  # noqa: E402
from services.web_app_generator import WebAppError, generate_web_app  # noqa: E402

SPEC = "TODO管理アプリ。タスクを追加・完了・削除できる。"


def check(name: str, condition: bool, detail: str = "") -> None:
    if not condition:
        raise SystemExit(f"FAIL: {name} {detail}".rstrip())
    print(f"PASS: {name}")


def run(command: list[str], cwd: Path | None = None, env: dict | None = None) -> None:
    print(f"$ {' '.join(command)}")
    subprocess.run(command, cwd=cwd, env=env, check=True)


def http_json(url: str, *, method: str = "GET", payload: dict | None = None):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(request, timeout=10) as response:
        body = response.read().decode("utf-8")
        return response.status, json.loads(body) if body else None


def wait_for(url: str, timeout: float = 30.0) -> None:
    deadline = time.time() + timeout
    last_error: Exception | None = None
    while time.time() < deadline:
        try:
            status, _ = http_json(url)
            if status == 200:
                return
        except (urllib.error.URLError, TimeoutError) as exc:
            last_error = exc
        time.sleep(0.5)
    raise SystemExit(f"FAIL: server did not become ready: {url}: {last_error}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", default="webapp-e2e")
    parser.add_argument("--force", action="store_true", help="既存テストワークスペースを再生成する")
    parser.add_argument("--skip-install", action="store_true")
    parser.add_argument("--skip-docker", action="store_true")
    args = parser.parse_args()

    base = ROOT / "data" / "workspace"
    try:
        workspace = resolve_workspace(base, args.workspace, SPEC)
    except CodingAgentRunError as exc:
        check("reject workspace traversal", False, str(exc))
        raise
    check("reject workspace traversal", True)

    try:
        resolve_workspace(base, "../escape", SPEC)
    except CodingAgentRunError:
        print("PASS: reject ../ escape")
    else:
        raise SystemExit("FAIL: path traversal was accepted")

    result = generate_web_app(workspace, SPEC, title="E2E TODO", force=args.force)
    check("generate project", len(result.files) > 10, str(workspace))
    try:
        generate_web_app(workspace, SPEC, title="Overwrite")
    except WebAppError:
        print("PASS: reject overwrite without force")
    else:
        raise SystemExit("FAIL: existing project was overwritten")

    backend = workspace / "backend"
    frontend = workspace / "frontend"

    if not args.skip_install:
        venv = backend / ".venv"
        if not (venv / "bin" / "python").exists():
            run([sys.executable, "-m", "venv", str(venv)])
        python = str(venv / "bin" / "python")
        run([python, "-m", "pip", "install", "-q", "-r", "requirements-dev.txt"], backend)

        if not (frontend / "node_modules").exists():
            run(["npm", "install"], frontend)
    else:
        python = str(backend / ".venv" / "bin" / "python")

    run([python, "-m", "pytest", "-q"], backend)
    check("backend API tests", True)
    run(["npm", "test"], frontend)
    check("frontend tests", True)
    run(["npm", "run", "build"], frontend)
    check("frontend build", True)

    db_path = workspace / "backend" / "data" / "e2e.db"
    if db_path.exists():
        db_path.unlink()
    env = dict(os.environ, TODO_DB_PATH=str(db_path))
    server = subprocess.Popen(
        [python, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000"],
        cwd=backend,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        wait_for("http://127.0.0.1:8000/healthz")
        check("/healthz", True)
        status, created = http_json(
            "http://127.0.0.1:8000/api/todos", method="POST", payload={"title": "e2e task"}
        )
        check("SQLite create", status in (200, 201) and created["title"] == "e2e task")
        _, listed = http_json("http://127.0.0.1:8000/api/todos")
        check("SQLite list", any(item["id"] == created["id"] for item in listed))
        status, updated = http_json(
            f"http://127.0.0.1:8000/api/todos/{created['id']}",
            method="PATCH",
            payload={"completed": True},
        )
        check("SQLite update", status == 200 and updated["completed"] is True)
        status, _ = http_json(
            f"http://127.0.0.1:8000/api/todos/{created['id']}", method="DELETE"
        )
        check("SQLite delete", status == 204)
    finally:
        server.terminate()
        server.wait(timeout=10)

    if not args.skip_docker:
        try:
            subprocess.run(
                ["docker", "info"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True
            )
        except (subprocess.CalledProcessError, FileNotFoundError):
            print("SKIP: docker daemon is not available")
        else:
            try:
                run(["docker", "compose", "up", "--build", "-d"], workspace)
                wait_for("http://127.0.0.1:8000/healthz", timeout=60)
                check("docker /healthz", True)
                with urllib.request.urlopen("http://127.0.0.1:5173/", timeout=10) as response:
                    html = response.read().decode("utf-8")
                check("docker frontend", "<title>E2E TODO</title>" in html)
            finally:
                subprocess.run(
                    ["docker", "compose", "down"],
                    cwd=workspace,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
    print("E2E OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
