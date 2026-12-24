from __future__ import annotations

import http.client
import json
import threading
from datetime import date
from urllib.parse import urlencode

import pytest

from core.config import Settings
from core.focus import FocusStore
from core.gui_write import GuiWriteStore
from core.knowledge import KnowledgeStore
from core.study import StudyStore
from services.gui_server import create_server


def settings(tmp_path):
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


@pytest.fixture
def server(tmp_path):
    data_root = tmp_path / "data"
    data_root.mkdir()
    StudyStore(data_root / "study.db").add_session(
        studied_on="2026-12-15", course="os", minutes=45, material="教科書"
    )
    knowledge = KnowledgeStore(data_root / "knowledge.db")
    source = knowledge.add_source(
        title="機械学習の基礎",
        content="機械学習はデータから学ぶ。深層学習はその一部。",
        kind="article",
        tags=["ai"],
    )
    knowledge.add_source(
        title="<script>alert(1)</script>",
        content="危険なタイトルの確認用。",
        kind="note",
    )

    gui = create_server(settings(tmp_path), "127.0.0.1", 0)
    thread = threading.Thread(target=gui.serve_forever, daemon=True)
    thread.start()
    try:
        yield gui, source["id"]
    finally:
        gui.shutdown()
        gui.server_close()
        thread.join(timeout=5)


def request(server, method, path, headers=None):
    host, port = server.server_address[:2]
    connection = http.client.HTTPConnection(host, port, timeout=5)
    try:
        if method in ("GET", "HEAD"):
            connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            connection.putheader("Host", headers.get("Host") if headers else f"{host}:{port}")
            connection.putheader("Accept-Encoding", "identity")
            connection.endheaders()
        else:
            connection.request(method, path, headers=headers or {})
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read().decode("utf-8")
    finally:
        connection.close()


def test_dashboard_and_pages(server):
    gui, source_id = server
    status, headers, body = request(gui, "GET", "/")
    assert status == 200
    assert "概要" in body
    assert "学習時間" in body
    assert "読み取り専用" in body
    assert "1. 今日のTODO" in body
    assert "3. Study Analytics" in body
    assert "6. 講義処理ジョブ" in body
    assert "7. Watcher稼働状態" in body
    assert "8. RyotaOSバージョン" in body
    assert "RyotaOS v" in body
    assert "default-src 'none'" in headers["Content-Security-Policy"]
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Cache-Control"] == "no-store"
    assert headers["Permissions-Policy"] == "geolocation=(), camera=(), microphone=()"
    assert headers["Cross-Origin-Resource-Policy"] == "same-origin"

    status, _, body = request(gui, "GET", "/study")
    assert status == 200
    assert "教科書" in body

    status, _, body = request(gui, "GET", "/university")
    assert status == 200
    assert "大学整理" in body
    assert "移動計画プレビュー" in body
    assert "読み取り専用" in body

    status, _, body = request(gui, "GET", "/control")
    assert status == 200
    assert "Agent Control Center" in body
    assert "Main Agent" in body
    assert "承認待ち操作" in body
    assert "Multi-Agent 設計レビュー" in body
    assert "タスクを入力すると" in body
    assert "読み取り専用" in body
    assert "Agent 実行分析" in body
    assert "Skill 呼び出し履歴" in body
    assert "Tool Calling 成功率" in body
    assert "モデル使用状況" in body
    assert "エラー分類" in body
    assert "Local Coding Agent 実行履歴" in body

    status, _, body = request(gui, "GET", f"/knowledge?{urlencode({'q': '機械学習'})}")
    assert status == 200
    assert "機械学習の基礎" in body
    assert f"/knowledge/source?id={source_id}" in body

    status, _, body = request(gui, "GET", f"/knowledge?{urlencode({'tag': 'ai'})}")
    assert status == 200
    assert "機械学習の基礎" in body
    assert "危険なタイトル" not in body

    status, _, body = request(gui, "GET", f"/knowledge/source?id={source_id}")
    assert status == 200
    assert "深層学習" in body
    assert "機械学習の基礎" in body

    status, _, body = request(gui, "GET", "/fitness")
    assert status == 200
    assert "fitness.db" in body

    status, _, body = request(gui, "GET", "/career")
    assert status == 200
    assert "career.db" in body

    status, _, body = request(gui, "GET", "/planning")
    assert status == 200
    assert "計画" in body

    status, _, body = request(gui, "GET", "/focus")
    assert status == 200
    assert "focus.db はまだありません" in body


def test_control_center_multi_agent_review_and_latest_tests(tmp_path):
    cfg = settings(tmp_path)
    coding_dir = cfg.data_root / "logs"
    coding_dir.mkdir(parents=True)
    entry = {
        "timestamp": "2026-12-19T00:00:00+00:00",
        "status": "completed",
        "summary": "実装完了",
        "model": "qwen2.5-coder:14b",
        "duration_ms": 1000,
        "errors": [],
        "tool_calls": [],
        "tests": [
            {
                "command": ["pytest", "-q"],
                "outcome": "passed",
                "returncode": 0,
            }
        ],
    }
    (coding_dir / "coding_agent.jsonl").write_text(
        json.dumps(entry, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    GuiWriteStore(cfg.data_root / "gui_operations.db").create_operation(
        "study.session.add",
        {"course": "os", "minutes": 30},
        "session-hash",
    )

    gui = create_server(cfg, "127.0.0.1", 0)
    thread = threading.Thread(target=gui.serve_forever, daemon=True)
    thread.start()
    try:
        task = "ReactとFastAPIで筋トレ管理Webアプリを作って。認証機能を追加し、本番公開する"
        status, headers, body = request(
            gui, "GET", f"/control?{urlencode({'task': task})}"
        )
    finally:
        gui.shutdown()
        gui.server_close()
        thread.join(timeout=5)

    assert status == 200
    assert "Multi-Agent 設計レビュー" in body
    assert "意見の相違" in body
    assert "各エージェントの意見" in body
    assert "CEO Agent" in body
    assert "Security Engineer" in body
    assert "根拠" in body
    assert "懸念" in body
    assert "代替案" in body
    assert "ユーザー承認が必要" in body
    assert "承認待ち 1 件" in body
    assert "pytest -q" in body
    assert "passed" in body
    assert "Approval Center" in body
    assert "default-src 'none'" in headers["Content-Security-Policy"]


def test_focus_page_shows_active_goal_analytics_and_history(tmp_path):
    cfg = settings(tmp_path)
    store = FocusStore(cfg.data_root / "focus.db")
    store.set_goal(
        daily_minutes=60, weekly_minutes=300, subject="OS", default_session_minutes=45
    )
    today = date.today().isoformat()
    store.start_session(
        "OS",
        45,
        started_on=today,
        started_at=f"{today}T09:00:00+00:00",
    )
    store.end_session(
        actual_minutes=40, ended_at=f"{today}T09:40:00+00:00"
    )
    store.start_session(
        "DB",
        45,
        started_on=today,
        started_at=f"{today}T10:00:00+00:00",
    )
    experiment = store.create_experiment("朝 vs 夜", variant_a="朝", variant_b="夜")
    store.record_experiment_run(
        experiment.id, "a", focus_minutes=30, occurred_on=today
    )
    gui = create_server(cfg, "127.0.0.1", 0)
    thread = threading.Thread(target=gui.serve_forever, daemon=True)
    thread.start()
    try:
        status, _, body = request(gui, "GET", "/focus")
        assert status == 200
        assert "Focus Analytics" in body
        assert "Adaptive Focus" in body
        assert "時間帯別" in body
        assert "提案は要承認" in body
        assert "Focus Experiment" in body
        assert "朝 vs 夜" in body
        assert "断定しません" in body
        assert "OS" in body
        assert "DB" in body
        assert "一時停止中" in body or "集中中" in body
        assert "40分" in body
        assert "/write/focus" in body
    finally:
        gui.shutdown()
        gui.server_close()
        thread.join(timeout=5)


def test_html_is_escaped(server):
    gui, _ = server
    status, _, body = request(gui, "GET", "/knowledge")
    assert status == 200
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body
    assert "<script>alert(1)</script>" not in body


def test_head_and_read_only_methods(server):
    gui, _ = server
    status, headers, body = request(gui, "HEAD", "/")
    assert status == 200
    assert int(headers["Content-Length"]) > 0
    assert body == ""

    status, headers, body = request(gui, "POST", "/study")
    assert status == 405
    assert headers["Allow"] == "GET, HEAD"
    assert "読み取り専用" in body

    status, headers, body = request(gui, "POST", "/university")
    assert status == 405
    assert headers["Allow"] == "GET, HEAD"

    status, _, _ = request(gui, "DELETE", "/knowledge")
    assert status == 405


def test_host_header_must_be_loopback(server):
    gui, _ = server
    status, _, body = request(gui, "GET", "/", headers={"Host": "evil.example"})
    assert status == 403
    assert "loopback" in body


def test_create_server_rejects_remote_bind(tmp_path):
    with pytest.raises(ValueError, match="loopback"):
        create_server(settings(tmp_path), "0.0.0.0", 0)


def test_health_not_found_and_bad_source(server):
    gui, _ = server
    status, _, body = request(gui, "GET", "/healthz")
    assert status == 200
    assert body == "ok\n"

    status, _, body = request(gui, "GET", "/missing")
    assert status == 404
    assert "ページが見つかりません" in body

    status, _, _ = request(gui, "GET", "/knowledge/source")
    assert status == 400

    status, _, _ = request(gui, "GET", "/knowledge/source?id=unknown")
    assert status == 404


def test_host_header_rejects_userinfo_and_malformed_values(server):
    gui, _ = server
    for host in ("evil@127.0.0.1", "["):
        status, _, body = request(gui, "GET", "/", headers={"Host": host})
        assert status == 403
        assert "loopback" in body


def test_control_center_displays_benchmark_and_review_dashboard(tmp_path):
    cfg = settings(tmp_path)
    benchmark_dir = cfg.data_root / "benchmark"
    workspace_dir = cfg.data_root / "workspace"
    benchmark_dir.mkdir(parents=True)
    workspace_dir.mkdir(parents=True)
    report = {
        "model": "<script>alert(1)</script>",
        "finished_at": "2026-12-19T10:00:00+00:00",
        "benchmark_version": "2",
        "conditions": {"tool_prompt_profile": "explicit_schema"},
        "summary": {
            "cases_total": 1,
            "tasks_succeeded": 1,
            "task_success_rate": 1.0,
            "test_success_rate": 1.0,
            "tests_passed": 3,
            "tests_failed": 0,
            "tests_errors": 0,
            "total_tokens": 2345,
            "token_usage": {"input": 2000, "output": 345, "total": 2345},
            "tool_calls_total": 5,
            "tool_calls_succeeded": 4,
            "tool_calls_failed": 1,
            "unknown_tool_calls": 1,
            "invalid_tool_calls": 2,
            "repeated_fix_calls": 1,
            "security_violations": 1,
            "average_execution_time_ms": 4321,
            "average_inference_time_ms": 3000,
            "total_fix_attempts": 2,
            "auto_fix_cases_attempted": 1,
            "auto_fix_cases_succeeded": 1,
            "auto_fix_cases_failed": 0,
            "tool_calling_success_rate": 0.9,
            "memory_peak_mb": 300.0,
            "model_memory_peak_mb": 9000.0,
            "model_memory_vram_peak_mb": 8000.0,
            "failure_categories": {"none": 1},
        },
        "cases": [
            {
                "id": "python_bug_fix",
                "title": "<img src=x onerror=alert(1)>",
                "category": "python",
                "model": "<script>alert(1)</script>",
                "task_success": True,
                "failure_category": "none",
                "metrics": {
                    "execution_time_ms": 4321,
                    "inference_time_ms": 3000,
                    "fix_attempts": 2,
                    "memory_usage_mb": 300.0,
                    "model_memory_usage_mb": 9000.0,
                    "tool_calling_success_rate": 0.9,
                    "tests_passed": 3,
                    "tests_failed": 0,
                    "tests_errors": 0,
                    "security_violations": 0,
                    "tool_calls_total": 5,
                    "tool_calls_succeeded": 4,
                    "tool_calls_failed": 1,
                    "unknown_tool_calls": 0,
                    "invalid_tool_calls": 0,
                    "repeated_fix_calls": 0,
                    "tokens_total": 2345,
                },
            }
        ],
    }
    (benchmark_dir / "qwen-report.json").write_text(
        json.dumps(report, ensure_ascii=False), encoding="utf-8"
    )
    comparison = {
        "generated_at": "2026-12-19T11:00:00+00:00",
        "model": "gemma2:2b",
        "task": "FizzBuzz",
        "results": {
            "A": {
                "metrics": {
                    "test_success_rate": 0.5,
                    "bugs_found": 2,
                    "security_findings": 0,
                    "implementation_time_ms": 5000,
                    "inference_time_ms": 4000,
                    "token_usage": {"total": 1200},
                    "fixes": 1,
                }
            },
            "B": {
                "metrics": {
                    "test_success_rate": 1.0,
                    "bugs_found": 1,
                    "security_findings": 1,
                    "implementation_time_ms": 6500,
                    "inference_time_ms": 5200,
                    "token_usage": {"total": 1500},
                    "fixes": 0,
                    "review_findings": 3,
                }
            },
        },
    }
    (workspace_dir / "fizzbuzz-ab-report.json").write_text(
        json.dumps(comparison, ensure_ascii=False), encoding="utf-8"
    )

    gui = create_server(cfg, "127.0.0.1", 0)
    thread = threading.Thread(target=gui.serve_forever, daemon=True)
    thread.start()
    try:
        status, _, body = request(gui, "GET", "/control")
    finally:
        gui.shutdown()
        gui.server_close()
        thread.join(timeout=5)

    assert status == 200
    assert "Agent Performance Dashboard（Benchmark実測）" in body
    assert "モデル・タスク別結果（最新レポート）" in body
    assert "失敗分類（最新レポート）" in body
    assert "Multi-Agent Review あり/なし比較（A/B評価）" in body
    assert "最新A/Bの指標比較" in body
    assert "4321 ms" in body
    assert "9000 MB" in body
    assert "v2" in body
    assert "explicit_schema" in body
    assert "2,345" in body
    assert "未登録Tool" in body
    assert "Security違反" in body
    assert "同一修正拒否" in body
    assert "Tool成功/合計" in body
    assert "テスト成功率" in body
    assert "test_failure" not in body
    assert "python_bug_fix" in body
    assert "gemma2:2b" in body
    assert "50.0%" in body
    assert "+50.0%" in body
    assert "<script>alert(1)</script>" not in body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body
    assert "<img src=x onerror=alert(1)>" not in body


def post_form(server, path, data, headers=None):
    host, port = server.server_address[:2]
    connection = http.client.HTTPConnection(host, port, timeout=10)
    body = urlencode(data)
    try:
        connection.request(
            "POST",
            path,
            body=body,
            headers={
                "Host": f"{host}:{port}",
                "Content-Type": "application/x-www-form-urlencoded",
                **(headers or {}),
            },
        )
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read().decode("utf-8")
    finally:
        connection.close()


def test_gui_builder_generates_and_displays_result(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir(parents=True)
    GuiWriteStore(cfg.data_root / "gui_operations.db").create_operation(
        "study.session.add",
        {"course": "os", "minutes": 30},
        "builder-approval-hash",
    )
    gui = create_server(cfg, "127.0.0.1", 0)
    thread = threading.Thread(target=gui.serve_forever, daemon=True)
    thread.start()
    try:
        status, _, body = request(gui, "GET", "/builder")
        assert status == 200
        assert "アプリ生成" in body
        assert 'action="/builder"' in body
        assert "まだ生成結果はありません" in body
        assert "承認待ち" in body

        status, _, body = post_form(
            gui,
            "/builder",
            {
                "spec": "TODO管理アプリを作って。追加・完了・削除できる",
                "title": "GUI TODO",
                "workspace": "gui-builder-live",
            },
        )
        assert status == 200
        assert "画面構成" in body
        assert "タスク管理" in body
        assert "生成ファイル" in body
        assert "backend/app/main.py" in body
        assert "テスト結果" in body
        assert "auto-fix 履歴" in body
        assert "起動状態" in body
        assert "エラー" in body
        assert "承認待ち" in body
        assert "study.session.add" in body
        assert "未実行" in body
        assert "未起動" in body
        assert "GUI TODO" in body
        workspace = cfg.data_root / "workspace" / "gui-builder-live"
        assert (workspace / "backend" / "app" / "main.py").exists()
        assert (
            cfg.data_root / "builder" / "gui-builder-live-builder-report.json"
        ).exists()

        status, _, body = request(gui, "GET", "/builder")
        assert status == 200
        assert "gui-builder-live" in body
        assert "backend/app/main.py" in body

        status, _, body = post_form(
            gui,
            "/builder",
            {
                "spec": "TODO管理アプリを作って",
                "workspace": "gui-builder-live",
            },
        )
        assert status == 400
        assert "既存ワークスペースは変更しません" in body

        status, _, body = post_form(
            gui,
            "/builder",
            {"spec": "計算機を作って", "title": "<script>alert(1)</script>"},
        )
        assert status == 400
        assert "生成できるのは" in body
        assert "<script>alert(1)</script>" not in body
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body

        status, _, _ = post_form(
            gui,
            "/builder",
            {"spec": "TODO管理アプリを作って", "workspace": "evil-origin"},
            headers={"Origin": "https://evil.example"},
        )
        assert status == 403
        assert not (cfg.data_root / "workspace" / "evil-origin").exists()

        status, _, _ = post_form(gui, "/control", {"spec": "TODO"})
        assert status == 405
    finally:
        gui.shutdown()
        gui.server_close()
        thread.join(timeout=5)
