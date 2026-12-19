from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

from core.agent_control import control_center
from core.config import Settings
from core.gui_write import GuiWriteStore
from services.approval_flow import ApprovalFlow
from services.gui_server import create_server


def request(gui, method: str, path: str):
    url = f"http://127.0.0.1:{gui.server_port}{path}"
    req = __import__("urllib.request").request.Request(url, method=method)
    try:
        with urlopen(req, timeout=5) as response:
            return response.status, dict(response.headers), response.read().decode("utf-8")
    except HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read().decode("utf-8")


def settings(tmp_path):
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


def _approval_payload(report_id="auto-demo"):
    return {
        "report_id": report_id,
        "repo": "/repo",
        "worktree": "/repo-wt",
        "branch": "feature/auto-demo",
        "base": "main",
        "title": "feat: demo",
        "pr_body": "body",
        "files": "fizzbuzz.py\ntest_fizzbuzz.py",
        "merge_allowed": True,
        "tests_passed": 1,
        "tests_failed": 0,
        "review_decision": "approve",
        "model": "qwen2.5-coder:14b",
    }


def _autonomous_log(cfg: Settings, approval_id: str | None = None):
    log_dir = cfg.data_root / "logs"
    log_dir.mkdir(parents=True)
    entries = [
        {
            "timestamp": "2026-12-19T01:00:00+00:00",
            "report_id": "auto-old",
            "task": "古いタスク",
            "status": "blocked",
            "stage": "review",
            "branch": "feature/old",
            "base": "main",
            "model": "qwen2.5-coder:14b",
            "tests": {"ok": False, "passed": 0, "failed": 1, "errors": 0},
            "design_decision": "approve_with_comments",
            "design_requires_approval": False,
            "design_disagreements": 0,
            "design_disagreement_items": [],
            "review_decision": "request_changes",
            "review_requires_approval": False,
            "review_findings": 1,
            "review_finding_items": ["テスト不足"],
            "security_findings": 0,
            "merge_allowed": False,
            "merge_reasons": ["テスト失敗"],
            "retries": {"fixes": 2, "duplicate_calls": 0, "steps": 4},
            "timings": {"total_ms": 5000, "test_ms": 1000},
            "tokens": {"input": 500, "output": 100, "total": 600},
            "approval_id": None,
            "approval_status": None,
        },
        {
            "timestamp": "2026-12-19T02:00:00+00:00",
            "report_id": "auto-demo",
            "task": "FizzBuzz を実装する",
            "status": "awaiting_approval",
            "stage": "approval",
            "branch": "feature/auto-demo",
            "base": "main",
            "worktree": "/repo-wt",
            "model": "qwen2.5-coder:14b",
            "tests": {"ok": True, "passed": 1, "failed": 0, "errors": 0},
            "design_decision": "approve_with_comments",
            "design_requires_approval": False,
            "design_disagreements": 1,
            "design_disagreement_items": [
                {
                    "topic": "テスト戦略",
                    "summary": "QA は境界値追加を推奨",
                    "requires_user_approval": False,
                }
            ],
            "review_decision": "approve",
            "review_requires_approval": False,
            "review_findings": 0,
            "review_finding_items": [],
            "security_findings": 0,
            "merge_allowed": True,
            "merge_reasons": [],
            "retries": {"fixes": 1, "duplicate_calls": 0, "steps": 3},
            "timings": {
                "total_ms": 1234,
                "branch_ms": 10,
                "design_ms": 20,
                "implement_ms": 900,
                "test_ms": 100,
                "review_ms": 30,
            },
            "tokens": {"input": 1000, "output": 200, "total": 1200},
            "approval_id": approval_id,
            "approval_status": "PREVIEWED",
            "report_file": "/data/autonomous_dev/auto-demo-report.json",
        },
    ]
    (log_dir / "autonomous_development.jsonl").write_text(
        "\n".join(json.dumps(entry, ensure_ascii=False) for entry in entries) + "\n",
        encoding="utf-8",
    )


def _preview_delivery(cfg: Settings) -> str:
    cfg.data_root.mkdir(parents=True, exist_ok=True)
    store = GuiWriteStore(cfg.data_root / "gui_operations.db")
    flow = ApprovalFlow(cfg, store=store, dry_run=True)
    created = flow.create("dev.autonomous.deliver", _approval_payload(), "autonomous-development")
    return created["operation"]["id"]


def test_control_center_reads_autonomous_tasks_reviews_and_model_tokens(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir(parents=True)
    approval_id = _preview_delivery(cfg)
    _autonomous_log(cfg, approval_id)
    coding_dir = cfg.data_root / "logs"
    (coding_dir / "coding_agent.jsonl").write_text(
        json.dumps(
            {
                "timestamp": "2026-12-19T02:00:00+00:00",
                "status": "completed",
                "summary": "実装完了",
                "model": "qwen2.5-coder:14b",
                "duration_ms": 900,
                "inference_ms": 800,
                "tokens_in": 1000,
                "tokens_out": 200,
                "errors": [],
                "tool_calls": [],
            }
        ),
        encoding="utf-8",
    )

    data = control_center(cfg, now=datetime(2026, 12, 19, 3, 0, tzinfo=UTC))

    assert data["autonomous"]["available"] is True
    tasks = data["autonomous_tasks"]
    assert [task["report_id"] for task in tasks] == ["auto-demo", "auto-old"]
    latest = tasks[0]
    assert latest["status"] == "awaiting_approval"
    assert latest["stage"] == "approval"
    assert latest["branch"] == "feature/auto-demo"
    assert latest["tests"]["passed"] == 1
    assert latest["design_disagreements"] == 1
    assert latest["design_disagreement_items"][0]["topic"] == "テスト戦略"
    assert latest["review_decision"] == "approve"
    assert latest["retries"]["fixes"] == 1
    assert latest["timings"]["total_ms"] == 1234
    assert latest["tokens"] == {"input": 1000, "output": 200, "total": 1200}
    assert latest["approval_status"] == "PREVIEWED"
    assert latest["approval_risk"] == "high"
    assert [task["report_id"] for task in data["current_tasks"]] == ["auto-demo"]
    assert data["reviews"][0]["design_disagreement_items"][0]["topic"] == "テスト戦略"
    assert data["reviews"][1]["review_finding_items"] == ["テスト不足"]
    pending = data["pending_approvals"]
    assert len(pending) == 1
    assert pending[0]["id"] == approval_id
    assert pending[0]["risk"] == "high"
    assert pending[0]["autonomous"] is True
    models = {item["model"]: item for item in data["model_usage"]}
    assert models["qwen2.5-coder:14b"]["tokens_in"] == 1000
    assert models["qwen2.5-coder:14b"]["tokens_out"] == 200
    assert models["qwen2.5-coder:14b"]["tokens_total"] == 1200
    assert models["qwen2.5-coder:14b"]["inference_ms"] == 800


def test_control_center_without_autonomous_log_does_not_create_files(tmp_path):
    cfg = settings(tmp_path)
    data = control_center(cfg, now=datetime(2026, 12, 19, tzinfo=UTC))
    assert data["autonomous"]["available"] is False
    assert data["autonomous_tasks"] == []
    assert data["current_tasks"] == []
    assert data["reviews"] == []
    assert not (cfg.data_root / "logs" / "autonomous_development.jsonl").exists()
    assert not (cfg.data_root / "gui_operations.db").exists()


def test_control_page_shows_autonomous_tasks_reviews_tests_and_pending_approval(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir(parents=True)
    approval_id = _preview_delivery(cfg)
    _autonomous_log(cfg, approval_id)
    (cfg.data_root / "logs" / "coding_agent.jsonl").write_text(
        json.dumps(
            {
                "timestamp": "2026-12-19T02:00:00+00:00",
                "status": "completed",
                "summary": "実装完了",
                "model": "qwen2.5-coder:14b",
                "duration_ms": 900,
                "inference_ms": 800,
                "tokens_in": 1000,
                "tokens_out": 200,
                "errors": [],
                "tool_calls": [],
            }
        ),
        encoding="utf-8",
    )

    gui = create_server(cfg, "127.0.0.1", 0)
    thread = threading.Thread(target=gui.serve_forever, daemon=True)
    thread.start()
    try:
        status, headers, body = request(gui, "GET", f"/control?{urlencode({'task': 'FizzBuzz'})}")
    finally:
        gui.shutdown()
        gui.server_close()
        thread.join(timeout=5)

    assert status == 200
    assert "default-src 'none'" in headers["Content-Security-Policy"]
    assert "実行中の自律開発タスク" in body
    assert "1 件が実行中・承認待ち" in body
    assert "自律開発タスク（テスト・タイミング・再試行）" in body
    assert "レビュー・意見の相違・Security" in body
    assert "auto-demo" in body
    assert "feature/auto-demo" in body
    assert "OK 1pass/0fail/0err" in body
    assert "修正 1 / 重複 0" in body
    assert "1234ms" in body
    assert "1200" in body
    assert "テスト戦略" in body
    assert "承認待ち操作（high リスク・自律開発の承認を含む）" in body
    assert approval_id in body
    assert "モデル使用状況（トークン・推論時間）" in body
    assert "トークン合計" in body
