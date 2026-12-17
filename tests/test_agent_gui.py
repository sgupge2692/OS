from __future__ import annotations

import http.client
import json
import threading

import pytest

from core.config import Settings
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
def gui(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()
    StudyStore(cfg.data_root / "study.db").add_session(
        studied_on="2026-12-15", course="数学", minutes=45, material="教科書"
    )
    server = create_server(cfg, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, cfg
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def get(server, path):
    host, port = server.server_address[:2]
    connection = http.client.HTTPConnection(host, port, timeout=5)
    try:
        connection.request("GET", path, headers={"Host": f"{host}:{port}"})
        response = connection.getresponse()
        return response.status, dict(response.getheaders()), response.read().decode("utf-8")
    finally:
        connection.close()


def test_assistant_page_and_examples(gui):
    server, _ = gui
    status, headers, body = get(server, "/assistant")
    assert status == 200
    assert "自然言語の指示" in body
    assert "読み取り専用" in body
    assert "今日のTODO" in body
    assert "default-src 'none'" in headers["Content-Security-Policy"]


def test_daily_page_and_assistant_summary(gui):
    server, _ = gui
    status, _, body = get(server, "/daily")
    assert status == 200
    assert "今日の学習" in body
    assert "優先して確認すること" in body
    assert "未登録" in body
    assert "改善提案（実測値の根拠付き）" in body
    assert "推奨集中" in body

    status, _, body = get(server, "/assistant?q=%E4%BB%8A%E6%97%A5%E3%81%AE%E3%81%BE%E3%81%A8%E3%82%81")
    assert status == 200
    assert "実行済み" in body
    assert "daily.summary" in body
    assert "今日の学習" in body


def test_assistant_reads_existing_skill(gui):
    server, cfg = gui
    status, _, body = get(server, "/assistant?q=%E5%AD%A6%E7%BF%92%E7%8A%B6%E6%B3%81")
    assert status == 200
    assert "実行済み" in body
    assert "45 分" in body
    assert "university.study" in body
    log_path = cfg.log_file.parent / "agent_executions.jsonl"
    assert log_path.exists()
    entry = json.loads(log_path.read_text(encoding="utf-8").splitlines()[-1])
    assert entry["intent"] == "study.status"
    assert entry["status"] == "ok"
    assert entry["read_only"] is True


def test_assistant_blocks_writes(gui):
    server, cfg = gui
    status, _, body = get(
        server,
        "/assistant?q=%E3%80%8C%E6%95%B0%E5%AD%A6%E3%80%8D%E3%82%9245%E5%88%86%E5%8B%89%E5%BC%B7%E3%81%97%E3%81%9F",
    )
    assert status == 200
    assert "書き込み未実行" in body
    assert "読み取り専用" in body
    sessions = StudyStore(cfg.data_root / "study.db").list_sessions()
    assert len(sessions) == 1
    log_path = cfg.log_file.parent / "agent_executions.jsonl"
    entry = json.loads(log_path.read_text(encoding="utf-8").splitlines()[-1])
    assert entry["status"] == "needs_confirmation"
    assert entry["read_only"] is False


def test_assistant_unknown_and_escaped(gui):
    server, _ = gui
    status, _, body = get(server, "/assistant?q=%E3%81%93%E3%82%93%E3%81%AB%E3%81%A1%E3%81%AF")
    assert status == 200
    assert "意図を特定できませんでした" in body

    status, _, body = get(server, "/assistant?q=%3Cscript%3Ealert(1)%3C/script%3E")
    assert status == 200
    assert "<script>alert(1)</script>" not in body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body


def test_assistant_rejects_post(gui):
    server, _ = gui
    host, port = server.server_address[:2]
    connection = http.client.HTTPConnection(host, port, timeout=5)
    try:
        connection.request("POST", "/assistant", body="q=test", headers={"Host": f"{host}:{port}"})
        response = connection.getresponse()
        assert response.status == 405
        assert response.getheader("Allow") == "GET, HEAD"
    finally:
        connection.close()


def test_insights_page_is_read_only(gui):
    server, cfg = gui
    before = {
        path.name: path.read_bytes()
        for path in cfg.data_root.glob("*.db")
    }
    status, headers, body = get(server, "/insights")
    assert status == 200
    assert "根拠のある改善提案" in body
    assert "ドメイン別の実測値" in body
    assert "利用不可" in body
    assert "default-src 'none'" in headers["Content-Security-Policy"]
    after = {
        path.name: path.read_bytes()
        for path in cfg.data_root.glob("*.db")
    }
    assert before == after
    assert not (cfg.data_root / "focus.db").exists()
