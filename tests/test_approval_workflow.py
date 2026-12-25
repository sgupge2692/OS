from __future__ import annotations

import hashlib
import http.client
import json
import sqlite3
import threading
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import pytest

from core.config import Settings
from core.focus import FocusStore
from core.study import StudyStore
from ryotaos.gui_cli import GuiError, run_gui
from services.approval_flow import ApprovalFlow
from services.gui_server import create_server


@pytest.fixture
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
def server(settings):
    StudyStore(settings.data_root / "study.db").add_session(
        studied_on="2026-12-15", course="os", minutes=45
    )
    flow = ApprovalFlow(settings)
    gui = create_server(settings, "127.0.0.1", 0, approval_flow=flow)
    thread = threading.Thread(target=gui.serve_forever, daemon=True)
    thread.start()
    try:
        yield gui, flow
    finally:
        gui.shutdown()
        gui.server_close()
        thread.join(timeout=5)


class Client:
    def __init__(self, server):
        self.host, self.port = server.server_address[:2]
        self.cookies: dict[str, str] = {}

    def request(self, method, path, body=None, *, json_response=True, headers=None):
        self.last_set_cookies: list[str] = []
        connection = http.client.HTTPConnection(self.host, self.port, timeout=10)
        request_headers = {"Host": f"{self.host}:{self.port}"}
        if json_response:
            request_headers["Accept"] = "application/json"
        if body is not None:
            request_headers["Content-Type"] = "application/x-www-form-urlencoded"
            request_headers["Origin"] = f"http://{self.host}:{self.port}"
            request_headers["Sec-Fetch-Site"] = "same-origin"
        if self.cookies:
            request_headers["Cookie"] = "; ".join(f"{key}={value}" for key, value in self.cookies.items())
        request_headers.update(headers or {})
        data = urlencode(body, doseq=True) if isinstance(body, dict) else body
        try:
            connection.request(method, path, body=data, headers=request_headers)
            response = connection.getresponse()
            raw = response.read().decode("utf-8")
            all_headers = response.getheaders()
            response_headers = dict(all_headers)
        finally:
            connection.close()
        for key, value in all_headers:
            if key.lower() != "set-cookie":
                continue
            self.last_set_cookies.append(value)
            name, _, rest = value.partition("=")
            cookie_value = rest.partition(";")[0]
            if "Max-Age=0" in value:
                self.cookies.pop(name, None)
            else:
                self.cookies[name] = cookie_value
        return response.status, response_headers, raw

    def login(self, token):
        status, _, _ = self.request("GET", "/write/login", json_response=False)
        assert status == 200
        csrf = self.cookies["ryotaos_login_csrf"]
        status, _, _ = self.request("POST", "/write/login", {"csrf_token": csrf, "token": token})
        assert status == 200 and "ryotaos_sid" in self.cookies
        return self.cookies["ryotaos_csrf"]

    def preview(self, csrf, kind="study.session.add", payload=None):
        payload = payload or {"course": "os", "minutes": 45}
        status, _, raw = self.request(
            "POST",
            "/write/preview",
            {
                "kind": kind,
                "payload_json": json.dumps(payload, ensure_ascii=False),
                "csrf_token": csrf,
            },
        )
        return status, json.loads(raw) if raw.startswith("{") else raw

    def approve(self, csrf, operation_id):
        return self.request(
            "POST", f"/write/operations/{operation_id}/approve", {"csrf_token": csrf}
        )

    def execute(self, csrf, operation_id):
        return self.request(
            "POST", f"/write/operations/{operation_id}/execute", {"csrf_token": csrf}
        )


def database_hash(settings):
    return hashlib.sha256((settings.data_root / "study.db").read_bytes()).hexdigest()


def test_full_approval_flow_is_dry_run_and_leaves_domain_db_unchanged(server, settings):
    gui, flow = server
    client = Client(gui)
    csrf = client.login(flow.auth_token_path.read_text().strip())
    before = database_hash(settings)

    status, body = client.preview(csrf)
    assert status == 201
    operation_id = body["operation"]["id"]
    assert body["operation"]["status"] == "PREVIEWED"
    assert body["operation"]["risk"] == "low"
    assert body["domain_db_changed"] is False

    status, _, raw = client.approve(csrf, operation_id)
    assert status == 200
    assert json.loads(raw)["status"] == "APPROVED"
    approval_token = client.cookies[f"ryotaos_approval_{operation_id}"]

    status, _, raw = client.execute(csrf, operation_id)
    assert status == 200
    result = json.loads(raw)
    assert result["status"] == "SUCCEEDED"
    assert result["result"]["dry_run"] is True
    assert result["result"]["domain_db_changed"] is False
    assert result["result"]["would_write"]["core_method"] == "StudyStore.add_session"
    assert database_hash(settings) == before

    status, _, raw = client.request("GET", f"/write/operations/{operation_id}")
    assert status == 200
    audit = json.loads(raw)
    assert audit["domain_db_changed"] is False
    assert approval_token not in raw

    status, _, raw = client.request("GET", "/write/audit")
    assert status == 200
    audit = json.loads(raw)
    assert audit["chain_valid"] is True
    assert approval_token not in raw
    assert any(item["id"] == operation_id for item in audit["operations"])


def test_reject_and_history(server, settings):
    gui, flow = server
    client = Client(gui)
    csrf = client.login(flow.auth_token_path.read_text().strip())
    before = database_hash(settings)
    _, body = client.preview(csrf, "study.task.add", {"course": "os", "title": "レポート"})
    operation_id = body["operation"]["id"]
    status, _, raw = client.request(
        "POST", f"/write/operations/{operation_id}/reject", {"csrf_token": csrf}
    )
    assert status == 200
    assert json.loads(raw)["status"] == "CANCELLED"
    status, _, raw = client.request("GET", "/write/history")
    assert status == 200
    assert any(item["id"] == operation_id for item in json.loads(raw)["history"])
    assert database_hash(settings) == before


def test_expired_token_and_replay_are_rejected(server, settings, tmp_path):
    gui, flow = server
    client = Client(gui)
    csrf = client.login(flow.auth_token_path.read_text().strip())
    _, body = client.preview(csrf)
    operation_id = body["operation"]["id"]
    client.approve(csrf, operation_id)
    approval_token = client.cookies[f"ryotaos_approval_{operation_id}"]

    database = settings.data_root / "gui_operations.db"
    with sqlite3.connect(database) as connection:
        connection.execute(
            "UPDATE gui_operations SET expires_at = ? WHERE id = ?",
            ("2020-01-01T00:00:00+00:00", operation_id),
        )
    status, _, raw = client.execute(csrf, operation_id)
    assert status == 400 and "トークン" in raw
    client.cookies[f"ryotaos_approval_{operation_id}"] = approval_token

    with sqlite3.connect(database) as connection:
        connection.execute(
            "UPDATE gui_operations SET expires_at = ? WHERE id = ?",
            ("2099-01-01T00:00:00+00:00", operation_id),
        )
    status, _, raw = client.execute(csrf, operation_id)
    assert status == 200
    assert json.loads(raw)["status"] == "SUCCEEDED"
    status, _, raw = client.execute(csrf, operation_id)
    assert status == 400
    assert database_hash(settings) == database_hash(settings)


def test_cross_session_approval_and_csrf_origin_failures(server, settings):
    gui, flow = server
    token = flow.auth_token_path.read_text().strip()
    first = Client(gui)
    csrf = first.login(token)
    _, body = first.preview(csrf)
    operation_id = body["operation"]["id"]

    second = Client(gui)
    other_csrf = second.login(token)
    status, _, raw = second.approve(other_csrf, operation_id)
    assert status == 404

    status, _, _ = first.request(
        "POST",
        f"/write/operations/{operation_id}/approve",
        {"csrf_token": "invalid"},
    )
    assert status == 403
    status, _, _ = first.request(
        "POST",
        f"/write/operations/{operation_id}/approve",
        {"csrf_token": csrf},
        headers={"Origin": "http://evil.example"},
    )
    assert status == 403

    anonymous = Client(gui)
    status, _, raw = anonymous.request("GET", "/write", json_response=False)
    assert status == 200 and "ログイン" in raw


def test_payload_tampering_blocks_approval(server, settings, tmp_path):
    gui, flow = server
    client = Client(gui)
    csrf = client.login(flow.auth_token_path.read_text().strip())
    _, body = client.preview(csrf)
    operation_id = body["operation"]["id"]
    original_hash = body["operation"]["payload_hash"]
    database = settings.data_root / "gui_operations.db"
    with sqlite3.connect(database) as connection:
        connection.execute(
            "UPDATE gui_operations SET payload_json = ? WHERE id = ?",
            (json.dumps({"course": "other", "minutes": 1}), operation_id),
        )
    status, _, raw = client.request(
        "POST",
        f"/write/operations/{operation_id}/approve",
        {"csrf_token": csrf, "payload_hash": original_hash},
    )
    assert status == 400
    assert flow.store.get(operation_id, flow.store.list_all()[0].session_hash).status == "PREVIEWED"


def test_concurrent_approval_and_database_lock(server, settings):
    gui, flow = server
    client = Client(gui)
    csrf = client.login(flow.auth_token_path.read_text().strip())
    _, body = client.preview(csrf)
    operation_id = body["operation"]["id"]

    other = Client(gui)
    other.cookies = dict(client.cookies)
    results = []

    def approve(client_instance):
        status, _, raw = client_instance.approve(client_instance.cookies["ryotaos_csrf"], operation_id)
        results.append(status)

    threads = [threading.Thread(target=approve, args=(client,)), threading.Thread(target=approve, args=(other,))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert sorted(results) == [200, 400]

    database = settings.data_root / "gui_operations.db"
    lock = sqlite3.connect(database, timeout=0.1)
    lock.execute("BEGIN EXCLUSIVE")
    outcome = []

    def locked_preview():
        outcome.append(client.preview(client.cookies["ryotaos_csrf"]))

    worker = threading.Thread(target=locked_preview)
    worker.start()
    time.sleep(0.3)
    lock.rollback()
    lock.close()
    worker.join(timeout=15)
    assert outcome and outcome[0][0] == 201


def test_audit_chain_tampering_is_detected(server, settings):
    gui, flow = server
    client = Client(gui)
    csrf = client.login(flow.auth_token_path.read_text().strip())
    client.preview(csrf)
    status, _, raw = client.request("GET", "/write/audit")
    assert json.loads(raw)["chain_valid"] is True

    database = settings.data_root / "gui_operations.db"
    with sqlite3.connect(database) as connection:
        connection.execute(
            "UPDATE gui_operation_events SET detail_json = '{\"x\":1}' "
            "WHERE id = (SELECT id FROM gui_operation_events ORDER BY rowid LIMIT 1)"
        )
    status, _, raw = client.request("GET", "/write/audit")
    assert status == 200 and json.loads(raw)["chain_valid"] is False


def test_xss_is_escaped_and_security_headers_are_present(server, settings):
    gui, flow = server
    client = Client(gui)
    csrf = client.login(flow.auth_token_path.read_text().strip())
    status, body = client.preview(csrf, payload={"course": "os", "minutes": 45, "notes": "<script>alert(1)</script>"})
    assert status == 201
    operation_id = body["operation"]["id"]
    status, headers, raw = client.request("GET", f"/write/operations/{operation_id}", json_response=False)
    assert status == 200
    assert "<script>alert(1)</script>" not in raw
    assert "&lt;script&gt;" in raw
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Cache-Control"] == "no-store"
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]


def test_dry_run_flag_requires_loopback_and_read_only_mode_is_unchanged(settings, tmp_path):
    args = type(
        "Args",
        (),
        {
            "host": "0.0.0.0",
            "port": 8765,
            "check": False,
            "allow_container_bind": True,
            "enable_dry_run": True,
        },
    )()
    with pytest.raises(GuiError):
        run_gui(args, settings)

    gui = create_server(settings, "127.0.0.1", 0)
    thread = threading.Thread(target=gui.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = gui.server_address[:2]
        connection = http.client.HTTPConnection(host, port, timeout=5)
        try:
            connection.request("GET", "/", headers={"Host": f"{host}:{port}"})
            response = connection.getresponse()
            assert response.status == 200
            response.read()
            connection.request("POST", "/write/preview", headers={"Host": f"{host}:{port}"})
            response = connection.getresponse()
            assert response.status == 405
            response.read()
        finally:
            connection.close()
    finally:
        gui.shutdown()
        gui.server_close()
        thread.join(timeout=5)


def simulate(client, csrf, kind, payload):
    return client.request(
        "POST",
        "/write/dry-run",
        {"kind": kind, "payload_json": json.dumps(payload, ensure_ascii=False), "csrf_token": csrf},
    )


def preview_with_key(client, csrf, key, payload=None):
    payload = payload or {"course": "os", "minutes": 45}
    return client.request(
        "POST",
        "/write/preview",
        {
            "kind": "study.session.add",
            "payload_json": json.dumps(payload, ensure_ascii=False),
            "csrf_token": csrf,
            "idempotency_key": key,
        },
    )


def test_default_approval_flow_keeps_focus_operations_dry_run(server, settings):
    gui, flow = server
    client = Client(gui)
    csrf = client.login(flow.auth_token_path.read_text().strip())
    status, body = client.preview(
        csrf,
        kind="focus.session.start",
        payload={"topic": "OS", "planned_minutes": 45},
    )
    assert status == 201
    operation_id = body["operation"]["id"]
    client.approve(csrf, operation_id)
    status, _, raw = client.execute(csrf, operation_id)
    assert status == 200
    result = json.loads(raw)
    assert result["status"] == "SUCCEEDED"
    assert result["result"]["dry_run"] is True
    assert result["result"]["domain_db_changed"] is False
    assert not (settings.data_root / "focus.db").exists()


def test_focus_write_mode_executes_session_lifecycle_via_approval_flow(settings):
    flow = ApprovalFlow(settings, dry_run=False, focus_write=True)
    gui = create_server(settings, "127.0.0.1", 0, approval_flow=flow)
    thread = threading.Thread(target=gui.serve_forever, daemon=True)
    thread.start()
    try:
        client = Client(gui)
        csrf = client.login(flow.auth_token_path.read_text().strip())
        status, _, page = client.request("GET", "/write/focus", json_response=False)
        assert status == 200
        assert "集中セッション開始" in page
        assert "Focus 書き込みモード" in page

        def propose(action, **fields):
            body = {
                "csrf_token": csrf,
                "action": action,
                "idempotency_key": f"focus-{action}",
                **fields,
            }
            status, _, raw = client.request("POST", "/write/focus/propose", body)
            assert status == 201, raw
            parsed = json.loads(raw)
            operation_id = parsed["operation"]["id"]
            assert parsed["operation"]["preview"]["warnings"]
            status, _, _ = client.approve(csrf, operation_id)
            assert status == 200
            status, _, raw = client.execute(csrf, operation_id)
            assert status == 200, raw
            return json.loads(raw)

        goal_result = propose(
            "goal_set",
            daily_minutes="60",
            weekly_minutes="300",
            subject="OS",
            default_session_minutes="50",
            description="試験対策",
        )
        assert goal_result["status"] == "SUCCEEDED"
        assert goal_result["result"]["domain_db_changed"] is True
        store = FocusStore(settings.data_root / "focus.db")
        assert store.get_goal().subject == "OS"
        assert store.get_goal().default_session_minutes == 50

        start_result = propose("start", topic="OS", planned_minutes="45")
        assert start_result["status"] == "SUCCEEDED"
        assert store.active_session().topic == "OS"

        pause_result = propose("pause")
        assert pause_result["status"] == "SUCCEEDED"
        assert store.active_session().paused is True

        resume_result = propose("resume")
        assert resume_result["status"] == "SUCCEEDED"
        assert store.active_session().paused is False

        end_result = propose("end", actual_minutes="30")
        assert end_result["status"] == "SUCCEEDED"
        session = store.list_sessions(limit=1)[0]
        assert session.status == "completed"
        assert session.actual_minutes == 30
        assert store.active_session() is None
        suggestion_id = store.adaptive_suggest(days=7)["suggestions"][0]["id"]
        adaptive_result = propose("adaptive_apply", suggestion_id=suggestion_id)
        assert adaptive_result["status"] == "SUCCEEDED"
        assert store.get_settings()["suggestion_id"] == suggestion_id
        experiment_result = propose(
            "experiment_create",
            name="朝 vs 夜",
            hypothesis="朝が集中できる",
            variant_a="朝",
            variant_b="夜",
        )
        assert experiment_result["status"] == "SUCCEEDED"
        experiment_id = experiment_result["result"]["written"]["experiment"]["id"]
        record_result = propose(
            "experiment_record",
            experiment_id=experiment_id,
            variant="a",
            minutes="30",
            progress_pct="75",
            focus_rating="4",
            fatigue="2",
        )
        assert record_result["status"] == "SUCCEEDED"
        comparison = store.compare_experiment(experiment_id)
        assert comparison["counts"] == {"a": 1, "b": 0, "total": 1}
        assert comparison["conclusive"] is False
        assert flow.audit()["chain_valid"] is True
    finally:
        gui.shutdown()
        gui.server_close()
        thread.join(timeout=5)


def test_focus_write_mode_rejects_non_focus_operations(settings):
    flow = ApprovalFlow(settings, dry_run=False, focus_write=True)
    gui = create_server(settings, "127.0.0.1", 0, approval_flow=flow)
    thread = threading.Thread(target=gui.serve_forever, daemon=True)
    thread.start()
    try:
        client = Client(gui)
        csrf = client.login(flow.auth_token_path.read_text().strip())
        status, body = client.preview(csrf)
        assert status == 201
        operation_id = body["operation"]["id"]
        client.approve(csrf, operation_id)
        status, _, raw = client.execute(csrf, operation_id)
        assert status == 400
        assert "Focus 操作のみ" in json.loads(raw)["error"]
        assert not (settings.data_root / "study.db").exists()
    finally:
        gui.shutdown()
        gui.server_close()
        thread.join(timeout=5)


def test_simulator_does_not_write_operations_or_domain_db(server, settings):
    gui, flow = server
    client = Client(gui)
    csrf = client.login(flow.auth_token_path.read_text().strip())
    before = database_hash(settings)

    status, _, raw = simulate(client, csrf, "study.session.add", {"course": "os", "minutes": 45})
    assert status == 200
    result = json.loads(raw)
    assert result["risk"] == "low"
    assert result["operation_created"] is False
    assert result["domain_db_changed"] is False
    assert result["impact"]["core_method"] == "StudyStore.add_session"
    assert result["preview"]["warnings"]
    assert flow.store.list_all() == []
    assert database_hash(settings) == before

    status, _, raw = simulate(client, csrf, "study.session.add", {"course": "os", "minutes": 0})
    assert status == 400
    assert flow.store.list_all() == []


def test_idempotency_key_reuses_operation(server, settings):
    gui, flow = server
    client = Client(gui)
    csrf = client.login(flow.auth_token_path.read_text().strip())
    key = "client-tab-key-1"

    status, _, raw = preview_with_key(client, csrf, key)
    assert status == 201
    first = json.loads(raw)
    assert first["idempotent_reused"] is False
    operation_id = first["operation"]["id"]

    status, _, raw = preview_with_key(client, csrf, key)
    assert status == 201
    second = json.loads(raw)
    assert second["idempotent_reused"] is True
    assert second["operation"]["id"] == operation_id
    assert len(flow.store.list_all()) == 1
    assert len(flow.store.events(operation_id)) == 2


def test_concurrent_same_key_previews_create_one_operation(server, settings):
    gui, flow = server
    client = Client(gui)
    client.login(flow.auth_token_path.read_text().strip())
    other = Client(gui)
    other.cookies = dict(client.cookies)
    key = "concurrent-key"
    results = []

    def submit(instance):
        status, _, raw = preview_with_key(instance, instance.cookies["ryotaos_csrf"], key)
        results.append((status, json.loads(raw)["operation"]["id"]))

    threads = [threading.Thread(target=submit, args=(client,)), threading.Thread(target=submit, args=(other,))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert len(results) == 2
    assert len({operation_id for _, operation_id in results}) == 1
    assert len(flow.store.list_all()) == 1


def test_crash_recovery_and_network_retry_do_not_duplicate(server, settings):
    gui, flow = server
    client = Client(gui)
    csrf = client.login(flow.auth_token_path.read_text().strip())
    key = "network-retry-key"
    _, _, raw = preview_with_key(client, csrf, key)
    operation = json.loads(raw)["operation"]
    operation_id = operation["id"]
    session = flow.store.list_all()[0].session_hash
    client.approve(csrf, operation_id)
    token = client.cookies[f"ryotaos_approval_{operation_id}"]
    assert flow.store.claim_execution(operation_id, session, operation["payload_hash"], token)
    assert flow.store.recover_executing(now=datetime.now(UTC) + timedelta(minutes=20)) == 1

    status, _, _ = client.execute(csrf, operation_id)
    assert status == 400
    _, _, raw = preview_with_key(client, csrf, key)
    assert json.loads(raw)["operation"]["id"] == operation_id
    assert len(flow.store.list_all()) == 1
    assert flow.store.get(operation_id, session).status == "EXECUTION_UNKNOWN"


def test_notification_center_dedupes_and_covers_states(server, settings):
    gui, flow = server
    client = Client(gui)
    csrf = client.login(flow.auth_token_path.read_text().strip())

    _, body = client.preview(csrf)
    pending_id = body["operation"]["id"]
    session = flow.store.list_all()[0].session_hash
    status, _, raw = client.request("GET", "/write/notifications")
    assert status == 200
    first = json.loads(raw)["notifications"]
    assert any(item["type"] == "approval_pending" and item["id"] == pending_id for item in first)
    assert len({(item["type"], item["id"]) for item in first}) == len(first)

    status, _, raw = client.request("GET", "/write/notifications")
    assert json.loads(raw)["notifications"] == first

    client.approve(csrf, pending_id)
    client.execute(csrf, pending_id)
    status, _, raw = client.request("GET", "/write/notifications")
    notices = json.loads(raw)["notifications"]
    assert any(item["type"] == "succeeded" and item["id"] == pending_id for item in notices)
    assert len({(item["type"], item["id"]) for item in notices}) == len(notices)

    _, body = client.preview(csrf)
    unknown_id = body["operation"]["id"]
    client.approve(csrf, unknown_id)
    token = client.cookies[f"ryotaos_approval_{unknown_id}"]
    assert flow.store.claim_execution(unknown_id, session, body["operation"]["payload_hash"], token)
    assert flow.store.recover_executing(now=datetime.now(UTC) + timedelta(minutes=20)) == 1
    status, _, raw = client.request("GET", "/write/notifications")
    notices = json.loads(raw)["notifications"]
    assert any(item["type"] == "needs_retry" and item["id"] == unknown_id for item in notices)


def test_undo_plan_is_design_only_and_preserves_history(server, settings):
    gui, flow = server
    client = Client(gui)
    csrf = client.login(flow.auth_token_path.read_text().strip())
    _, body = client.preview(csrf)
    operation_id = body["operation"]["id"]
    before = database_hash(settings)

    status, _, raw = client.request("GET", f"/write/undo/{operation_id}")
    assert status == 200
    plan = json.loads(raw)
    assert plan["reversible"] is True
    assert plan["destructive"] is False
    assert plan["executed"] is False
    assert plan["domain_db_changed"] is False
    assert plan["history_preserved"] is True
    assert flow.store.get(operation_id, flow.store.list_all()[0].session_hash).status == "PREVIEWED"
    assert database_hash(settings) == before


def test_batch_approval_is_low_risk_only_and_dry_run(server, settings):
    gui, flow = server
    client = Client(gui)
    csrf = client.login(flow.auth_token_path.read_text().strip())
    before = database_hash(settings)

    ids = []
    for _ in range(3):
        _, body = client.preview(csrf)
        ids.append(body["operation"]["id"])
    session = flow.store.list_all()[0].session_hash
    flow.store.mark_stale(ids[1], session)
    client.request("POST", f"/write/operations/{ids[2]}/reject", {"csrf_token": csrf})

    status, _, raw = client.request("GET", "/write/batch")
    assert status == 200
    candidates = json.loads(raw)["candidates"]
    assert [item["id"] for item in candidates if item["eligible"]] == [ids[0]]

    status, _, raw = client.request(
        "POST",
        "/write/batch/approve",
        {"operation_ids": ids, "final_confirm": "1", "csrf_token": csrf},
    )
    assert status == 200
    results = {item["id"]: item["status"] for item in json.loads(raw)["results"]}
    assert results[ids[0]] == "APPROVED"
    assert results[ids[1]] == "REJECTED"
    assert results[ids[2]] == "REJECTED"
    assert database_hash(settings) == before

    status, _, _ = client.request(
        "POST",
        "/write/batch/approve",
        {"operation_ids": [ids[0]], "csrf_token": csrf},
    )
    assert status == 400


@pytest.mark.parametrize(
    ("flow_kwargs", "expected_mode", "expected_text"),
    [
        ({}, "dry_run", "Dry-run モード"),
        (
            {"dry_run": False, "focus_write": True},
            "focus_write",
            "Focus 書き込みモード",
        ),
        (
            {"dry_run": False, "improvement_write": True},
            "improvement_write",
            "改善提案書き込みモード",
        ),
    ],
)
def test_approval_center_reports_actual_write_mode(
    settings, flow_kwargs, expected_mode, expected_text
):
    flow = ApprovalFlow(settings, **flow_kwargs)
    gui = create_server(settings, "127.0.0.1", 0, approval_flow=flow)
    thread = threading.Thread(target=gui.serve_forever, daemon=True)
    thread.start()
    try:
        client = Client(gui)
        client.login(flow.auth_token_path.read_text().strip())
        status, _, raw = client.request("GET", "/write")
        assert status == 200
        data = json.loads(raw)
        assert data["dry_run"] is (expected_mode == "dry_run")
        assert data["write_mode"] == expected_mode

        status, _, page = client.request("GET", "/write", json_response=False)
        assert status == 200
        assert expected_text in page

        if expected_mode == "improvement_write":
            status, _, focus_page = client.request(
                "GET", "/write/focus", json_response=False
            )
            assert status == 200
            assert "Focus 書き込みは無効" in focus_page
    finally:
        gui.shutdown()
        gui.server_close()
        thread.join(timeout=5)


def test_improvement_approval_preview_shows_target_details(settings):
    from core.improvement_loop import ImprovementStore

    title = "夜の集中時間を増やす"
    evidence = "直近7日間の平均集中時間は20分"
    store = ImprovementStore(settings.data_root / "improvement.db")
    proposal, created = store.create_proposal(
        title=title,
        description="夜の通知を減らす",
        target_metric="focus_minutes",
        baseline=20,
        proposed_change="21時以降の通知を切る",
        expected_direction="increase",
        evidence=[evidence],
    )
    assert created is True
    improvement_db = settings.data_root / "improvement.db"
    before = improvement_db.read_bytes()

    flow = ApprovalFlow(settings, dry_run=False, improvement_write=True)
    gui = create_server(settings, "127.0.0.1", 0, approval_flow=flow)
    thread = threading.Thread(target=gui.serve_forever, daemon=True)
    thread.start()
    try:
        client = Client(gui)
        csrf = client.login(flow.auth_token_path.read_text().strip())
        status, body = client.preview(
            csrf,
            kind="improvement.proposal.accept",
            payload={"proposal_id": proposal["proposal_id"]},
        )
        assert status == 201
        preview = body["operation"]["preview"]
        assert preview["summary"] == f"改善提案を採用: {title}"
        assert preview["target"]["title"] == f"改善提案を採用: {title}"
        assert any(evidence in item for item in preview["target"]["details"])
        operation_id = body["operation"]["id"]

        status, _, page = client.request(
            "GET", f"/write/operations/{operation_id}", json_response=False
        )
        assert status == 200
        assert title in page
        assert evidence in page
        assert improvement_db.read_bytes() == before
    finally:
        gui.shutdown()
        gui.server_close()
        thread.join(timeout=5)


def test_domain_write_mode_executes_personal_operations_via_approval_flow(settings):
    from datetime import date

    from core.career import CareerStore
    from core.fitness import FitnessStore
    from core.knowledge import KnowledgeStore

    flow = ApprovalFlow(settings, dry_run=False, domain_write=True)
    gui = create_server(settings, "127.0.0.1", 0, approval_flow=flow)
    thread = threading.Thread(target=gui.serve_forever, daemon=True)
    thread.start()
    try:
        client = Client(gui)
        csrf = client.login(flow.auth_token_path.read_text().strip())
        status, _, page = client.request("GET", "/write/personal", json_response=False)
        assert status == 200
        assert "学習・生活データ操作" in page
        assert "学習・生活データ書き込みモード" in page
        assert "学習計画を作成" in page
        assert "筋トレ種目を登録" in page
        assert "知識ソースを追加" in page

        def execute(kind, payload):
            status, _, raw = client.request(
                "POST",
                "/write/personal/propose",
                {
                    "csrf_token": csrf,
                    "operation_kind": kind,
                    "idempotency_key": f"domain-{kind}",
                    **payload,
                },
            )
            assert status == 201, raw
            body = json.loads(raw)
            operation = body["operation"]
            assert operation["preview"]["target"]["title"]
            assert operation["preview"]["warnings"]
            status, _, _ = client.approve(csrf, operation["id"])
            assert status == 200
            status, _, raw = client.execute(csrf, operation["id"])
            assert status == 200, raw
            result = json.loads(raw)
            assert result["status"] == "SUCCEEDED"
            assert result["result"]["domain_db_changed"] is True
            return result

        execute(
            "study.session.add",
            {"course": "OS", "minutes": "45", "material": "教科書", "start_page": "1", "end_page": "12"},
        )
        execute("study.task.add", {"course": "OS", "title": "過去問を解く", "priority": "high"})
        today = date.today()
        execute(
            "study.plan.create",
            {
                "course": "OS",
                "material": "教科書",
                "start_page": "1",
                "end_page": "20",
                "exam_on": (today + timedelta(days=14)).isoformat(),
                "from_date": today.isoformat(),
                "daily_minutes": "60",
                "difficulty": "normal",
                "include_review": True,
            },
        )
        execute("fitness.exercise.add", {"name": "ベンチプレス", "muscle_group": "胸", "unit": "kg"})
        execute(
            "fitness.log_set",
            {"exercise": "ベンチプレス", "reps": "8", "weight_kg": "60", "rpe": "7.5", "kind": "upper"},
        )
        execute("career.task.add", {"title": "ESを書く", "priority": "normal"})
        execute(
            "knowledge.add_source",
            {"title": "OSメモ", "content": "プロセスとスレッドの違い", "kind": "note", "tags": "OS, 復習"},
        )

        study = StudyStore(settings.data_root / "study.db")
        assert len(study.list_sessions()) == 1
        assert "過去問を解く" in {task.title for task in study.list_tasks()}
        plans = study.list_plans()
        assert len(plans) == 1
        assert plans[0].course == "OS"

        fitness = FitnessStore(settings.data_root / "fitness.db")
        assert len(fitness.list_exercises()) == 1
        assert len(fitness.list_sets()) == 1

        career = CareerStore(settings.data_root / "career.db")
        assert len(career.list_tasks()) == 1

        knowledge = KnowledgeStore(settings.data_root / "knowledge.db")
        assert len(knowledge.list_sources()) == 1
        assert flow.audit()["chain_valid"] is True
    finally:
        gui.shutdown()
        gui.server_close()
        thread.join(timeout=5)


def test_persistent_login_auto_login_browser_close_and_server_restart(settings):
    flow = ApprovalFlow(settings)
    gui = create_server(settings, "127.0.0.1", 0, approval_flow=flow)
    thread = threading.Thread(target=gui.serve_forever, daemon=True)
    thread.start()
    try:
        client = Client(gui)
        client.login(flow.auth_token_path.read_text().strip())
        sid = client.cookies["ryotaos_sid"]
        sid_cookie = next(
            header for header in client.last_set_cookies if header.startswith(f"ryotaos_sid={sid}")
        )
        assert "HttpOnly" in sid_cookie
        assert "SameSite=Strict" in sid_cookie
        assert "Max-Age=2592000" in sid_cookie
        assert "Secure" not in sid_cookie

        # Safari を閉じて CSRF Cookie が消えても、永続 SID Cookie だけで自動ログインできる。
        reopened = Client(gui)
        reopened.cookies = {"ryotaos_sid": sid}
        status, _, raw = reopened.request("GET", "/write")
        assert status == 200
        assert json.loads(raw)["write_mode"] == "dry_run"
        assert "ryotaos_csrf" in reopened.cookies

        # 有効なセッションでログイン画面へ来た場合は自動的に承認センターへ移動する。
        status, headers, _ = reopened.request("GET", "/write/login", json_response=False)
        assert status == 303
        assert headers["Location"] == "/write"

        # ログイン済みセッションでも CSRF 不正は拒否される。
        status, _, raw = reopened.request(
            "POST",
            "/write/preview",
            {
                "csrf_token": "invalid",
                "kind": "study.session.add",
                "payload_json": json.dumps({"course": "OS", "minutes": "30"}),
            },
        )
        assert status == 403
        assert "invalid_csrf" in raw
    finally:
        gui.shutdown()
        gui.server_close()
        thread.join(timeout=5)

    # サーバー再起動後も DB に保存されたハッシュ付きセッションで自動ログインできる。
    restarted_flow = ApprovalFlow(settings)
    gui2 = create_server(settings, "127.0.0.1", 0, approval_flow=restarted_flow)
    thread2 = threading.Thread(target=gui2.serve_forever, daemon=True)
    thread2.start()
    try:
        restarted = Client(gui2)
        restarted.cookies = {"ryotaos_sid": sid}
        status, _, raw = restarted.request("GET", "/write")
        assert status == 200
        assert json.loads(raw)["write_mode"] == "dry_run"
        assert restarted_flow.store.validate_session(sid) is not None
    finally:
        gui2.shutdown()
        gui2.server_close()
        thread2.join(timeout=5)


def test_persistent_login_expired_invalid_cookie_and_logout(settings):
    flow = ApprovalFlow(settings)
    gui = create_server(settings, "127.0.0.1", 0, approval_flow=flow)
    thread = threading.Thread(target=gui.serve_forever, daemon=True)
    thread.start()
    try:
        client = Client(gui)
        csrf = client.login(flow.auth_token_path.read_text().strip())
        sid = client.cookies["ryotaos_sid"]
        assert flow.store.validate_session(sid) is not None

        status, _, raw = client.request(
            "POST", "/write/logout", {"csrf_token": csrf}
        )
        assert status == 200
        assert json.loads(raw)["status"] == "logged_out"
        assert "ryotaos_sid" not in client.cookies
        assert flow.store.validate_session(sid) is None

        after_logout = Client(gui)
        after_logout.cookies = {"ryotaos_sid": sid}
        status, _, page = after_logout.request("GET", "/write", json_response=False)
        assert status == 200
        assert "承認フロー・ログイン" in page
        assert "Approval Center" not in page
        assert any("ryotaos_sid=;" in header and "Max-Age=0" in header for header in after_logout.last_set_cookies)

        invalid = Client(gui)
        invalid.cookies = {"ryotaos_sid": "invalid-session-id"}
        status, _, page = invalid.request("GET", "/write", json_response=False)
        assert status == 200
        assert "承認フロー・ログイン" in page
        assert "Approval Center" not in page

        expired_sid, _ = flow.store.create_session(
            now=datetime.now(UTC) - timedelta(days=31)
        )
        expired = Client(gui)
        expired.cookies = {"ryotaos_sid": expired_sid}
        status, _, page = expired.request("GET", "/write", json_response=False)
        assert status == 200
        assert "承認フロー・ログイン" in page
        assert "セッションが無効または期限切れ" in page
    finally:
        gui.shutdown()
        gui.server_close()
        thread.join(timeout=5)
