from __future__ import annotations

import hashlib
import http.client
import sqlite3
import stat
import threading
from datetime import UTC, datetime, timedelta

import pytest

from core.config import Settings
from core.gui_write import (
    ALLOWED_TRANSITIONS,
    AUDIT_RETENTION_DAYS,
    STATUSES,
    TERMINAL_STATUSES,
    WRITE_OPERATIONS,
    AuthenticationError,
    FieldSpec,
    GuiWriteStore,
    InvalidStateError,
    OperationSpec,
    UnknownOperationError,
    WriteValidationError,
    allowed_origins,
    available_operations,
    check_write_request,
    ensure_auth_token,
    hash_payload,
    hash_token,
    normalize_payload,
    session_cookie_header,
    target_snapshot,
    verify_auth_token,
)
from core.study import StudyStore
from services.gui_server import create_server, dispatch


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
def store(tmp_path):
    return GuiWriteStore(tmp_path / "data" / "gui_operations.db")


def session_hash() -> str:
    return hash_token("local-session")


def previewed(store, session):
    operation = store.create_operation("study.session.add", {"course": "os", "minutes": "45"}, session)
    target = hash_payload({"snapshot": "before"})
    store.save_preview(
        operation.id,
        session,
        operation.payload_hash,
        {"summary": "学習45分", "target_record_ids": []},
        target,
    )
    return store.get(operation.id, session), target


def approved(store, session):
    operation, target = previewed(store, session)
    approved_operation, token = store.approve(operation.id, session, operation.payload_hash)
    return approved_operation, token, target


def test_registry_defines_low_operations_and_writes_are_disabled():
    assert len(WRITE_OPERATIONS) == 25
    assert {"self_improve.accept", "self_improve.reject"} <= set(WRITE_OPERATIONS)
    assert all(spec.risk == "low" for spec in WRITE_OPERATIONS.values())
    assert all(spec.max_items == 1 for spec in WRITE_OPERATIONS.values())
    assert available_operations() == {}
    assert set(STATUSES) == set(ALLOWED_TRANSITIONS)
    assert all(target in STATUSES for targets in ALLOWED_TRANSITIONS.values() for target in targets)
    assert set(TERMINAL_STATUSES) <= set(STATUSES)
    with pytest.raises(UnknownOperationError):
        normalize_payload("unknown.operation", {})


def test_normalize_payload_coerces_and_rejects_invalid_values():
    payload = normalize_payload(
        "study.session.add",
        {"course": "  os  ", "minutes": "45", "studied_on": "2026-12-15", "notes": "  復習  "},
    )
    assert payload == {"course": "os", "minutes": 45, "studied_on": "2026-12-15", "notes": "復習"}
    assert hash_payload(payload) == hash_payload(dict(reversed(list(payload.items()))))

    with pytest.raises(WriteValidationError, match="必須"):
        normalize_payload("study.session.add", {"minutes": 45})
    with pytest.raises(WriteValidationError, match="許可されていない"):
        normalize_payload("study.session.add", {"course": "os", "minutes": 45, "evil": 1})
    with pytest.raises(WriteValidationError, match="長すぎます"):
        normalize_payload("study.session.add", {"course": "os", "minutes": 45, "notes": "x" * 2001})
    with pytest.raises(WriteValidationError, match="不正"):
        normalize_payload("study.task.add", {"course": "os", "title": "t", "priority": "urgent"})
    with pytest.raises(WriteValidationError, match="日付形式"):
        normalize_payload("study.session.add", {"course": "os", "minutes": 45, "studied_on": "12/15"})
    with pytest.raises(WriteValidationError, match="小さすぎます"):
        normalize_payload("study.session.add", {"course": "os", "minutes": 0})
    with pytest.raises(WriteValidationError, match="一括操作"):
        normalize_payload("study.session.add", {"items": [{"course": "os", "minutes": 45}]})


def test_full_lifecycle_and_audit_chain(store):
    session = session_hash()
    operation = store.create_operation("study.session.add", {"course": "os", "minutes": 45}, session, request_id="r1")
    assert operation.status == "DRAFT"
    assert operation.payload == {"course": "os", "minutes": 45}
    assert "approval_token_hash" not in operation.to_dict()

    target = hash_payload({"snapshot": "before"})
    preview = store.save_preview(
        operation.id,
        session,
        operation.payload_hash,
        {"summary": "学習45分", "target_record_ids": []},
        target,
        request_id="r2",
    )
    assert preview.status == "PREVIEWED"
    assert preview.preview_target_hash == target
    assert preview.preview_version == 1

    approved_operation, token = store.approve(operation.id, session, operation.payload_hash)
    assert approved_operation.status == "APPROVED"
    assert token and len(token) >= 32
    assert store.get(operation.id, session).status == "APPROVED"

    assert store.claim_execution(operation.id, session, operation.payload_hash, token)
    assert store.get(operation.id, session).status == "EXECUTING"
    assert not store.claim_execution(operation.id, session, operation.payload_hash, token)

    finished = store.finish_execution(operation.id, session, success=True, result={"created": 1})
    assert finished.status == "SUCCEEDED"
    assert finished.result == {"created": 1}
    assert finished.finished_at

    names = [event["event"] for event in store.events(operation.id)]
    assert names == [
        "operation.created",
        "preview.saved",
        "operation.approved",
        "execution.claimed",
        "execution.succeeded",
    ]
    assert store.verify_audit_chain()
    with pytest.raises(InvalidStateError):
        store.finish_execution(operation.id, session, success=True)


def test_session_scoping_hides_and_blocks_other_sessions(store):
    session = session_hash()
    other = hash_token("other-session")
    operation, _ = previewed(store, session)
    assert store.get(operation.id, other) is None
    assert store.list_operations(other) == []
    assert len(store.list_operations(session)) == 1

    with pytest.raises(InvalidStateError):
        store.save_preview(operation.id, other, operation.payload_hash, {}, "x")
    with pytest.raises(InvalidStateError):
        store.approve(operation.id, other, operation.payload_hash)
    with pytest.raises(InvalidStateError):
        store.cancel(operation.id, other)
    assert not store.claim_execution(operation.id, other, operation.payload_hash, "token")


def test_payload_hash_and_token_mismatch_are_rejected(store):
    session = session_hash()
    operation = store.create_operation("study.session.add", {"course": "os", "minutes": 45}, session)
    wrong = hash_payload({"course": "other", "minutes": 45})
    with pytest.raises(InvalidStateError, match="payload"):
        store.save_preview(operation.id, session, wrong, {}, "x")

    previewed_operation, target = previewed(store, session)
    with pytest.raises(InvalidStateError, match="payload"):
        store.approve(previewed_operation.id, session, wrong)
    approved_operation, token = store.approve(
        previewed_operation.id, session, previewed_operation.payload_hash
    )
    assert not store.claim_execution(approved_operation.id, session, wrong, token)
    assert not store.claim_execution(approved_operation.id, session, approved_operation.payload_hash, "wrong")
    assert store.get(approved_operation.id, session).status == "APPROVED"


def test_expiry_prevents_approval_and_execution(store, tmp_path):
    session = session_hash()
    operation, _ = previewed(store, session)
    database = tmp_path / "data" / "gui_operations.db"
    with sqlite3.connect(database) as connection:
        connection.execute(
            "UPDATE gui_operations SET preview_expires_at = ? WHERE id = ?",
            ((datetime.now(UTC) - timedelta(minutes=1)).isoformat(), operation.id),
        )
    with pytest.raises(InvalidStateError, match="有効期限"):
        store.approve(operation.id, session, operation.payload_hash)

    approved_operation, token, _ = approved(store, session)
    with sqlite3.connect(database) as connection:
        connection.execute(
            "UPDATE gui_operations SET expires_at = ? WHERE id = ?",
            ((datetime.now(UTC) - timedelta(minutes=1)).isoformat(), approved_operation.id),
        )
    assert not store.claim_execution(
        approved_operation.id, session, approved_operation.payload_hash, token
    )

    other = store.create_operation("study.task.add", {"course": "os", "title": "t"}, session)
    assert store.expire_due(now=datetime.now(UTC) + timedelta(minutes=31)) >= 1
    assert store.get(other.id, session).status == "EXPIRED"
    with pytest.raises(InvalidStateError):
        store.cancel(other.id, session)


def test_target_change_marks_preview_stale_and_requires_repreview(store):
    session = session_hash()
    operation, target = previewed(store, session)
    assert store.check_target(operation.id, session, target)
    assert not store.check_target(operation.id, session, hash_payload({"snapshot": "after"}))

    stale = store.mark_stale(operation.id, session)
    assert stale.status == "PREVIEW_STALE"
    with pytest.raises(InvalidStateError):
        store.approve(operation.id, session, operation.payload_hash)
    again = store.save_preview(
        operation.id,
        session,
        operation.payload_hash,
        {"summary": "再プレビュー", "target_record_ids": []},
        hash_payload({"snapshot": "after"}),
    )
    assert again.status == "PREVIEWED"
    assert "preview.stale" in [event["event"] for event in store.events(operation.id)]


def test_crashed_execution_becomes_unknown_without_retry(store):
    session = session_hash()
    operation, token, _ = approved(store, session)
    assert store.claim_execution(operation.id, session, operation.payload_hash, token)
    assert store.recover_executing(now=datetime.now(UTC) + timedelta(minutes=20)) == 1
    assert store.get(operation.id, session).status == "EXECUTION_UNKNOWN"
    assert not store.claim_execution(operation.id, session, operation.payload_hash, token)
    assert "execution.unknown" in [event["event"] for event in store.events(operation.id)]


def test_audit_chain_detects_tampering_and_survives_pruning(store, tmp_path):
    session = session_hash()
    for minutes in range(3):
        store.create_operation(
            "study.session.add",
            {"course": "os", "minutes": minutes + 1},
            session,
            request_id=f"r{minutes}",
        )
    assert store.verify_audit_chain()

    database = tmp_path / "data" / "gui_operations.db"
    with sqlite3.connect(database) as connection:
        connection.execute(
            "UPDATE gui_operation_events SET detail_json = '{\"tampered\":true}' "
            "WHERE id = (SELECT id FROM gui_operation_events ORDER BY rowid LIMIT 1)"
        )
    assert not store.verify_audit_chain()

    pruned = store.prune_events(now=datetime.now(UTC) + timedelta(days=AUDIT_RETENTION_DAYS + 1))
    assert pruned == 3
    assert store.verify_audit_chain()
    store.create_operation("study.session.add", {"course": "os", "minutes": 9}, session)
    assert store.verify_audit_chain()
    assert len(store.events(store.list_operations(session)[0].id)) == 1


def test_database_permissions_are_hardened(store, tmp_path):
    database = tmp_path / "data" / "gui_operations.db"
    assert stat.S_IMODE(tmp_path.joinpath("data").stat().st_mode) == 0o700
    assert stat.S_IMODE(database.stat().st_mode) == 0o600
    store.list_operations(session_hash())
    for suffix in ("-wal", "-shm"):
        path = tmp_path / "data" / f"gui_operations.db{suffix}"
        if path.exists():
            assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_target_snapshot_does_not_create_domain_db(settings):
    before = hash_payload({"store": "study", "tables": {}, "missing": True})
    assert target_snapshot(settings, "study") == before
    assert not (settings.data_root / "study.db").exists()

    StudyStore(settings.data_root / "study.db").add_session(
        studied_on="2026-12-15", course="os", minutes=45
    )
    after = target_snapshot(settings, "study")
    assert after != before
    digest = hashlib.sha256((settings.data_root / "study.db").read_bytes()).hexdigest()
    target_snapshot(settings, "study")
    assert hashlib.sha256((settings.data_root / "study.db").read_bytes()).hexdigest() == digest
    with pytest.raises(UnknownOperationError):
        target_snapshot(settings, "unknown")


def test_auth_token_file_is_local_and_0600(tmp_path):
    path = tmp_path / "gui_auth_token"
    token = ensure_auth_token(path)
    assert token and verify_auth_token(path, token)
    assert not verify_auth_token(path, "wrong")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert ensure_auth_token(path) == token


def test_sessions_csrf_and_request_validation(store):
    session, csrf = store.create_session()
    row = store.validate_session(session)
    assert row is not None
    assert row["csrf_hash"] == hash_token(csrf)
    assert "HttpOnly" in session_cookie_header(session)
    assert "SameSite=Strict" in session_cookie_header(session)
    assert "Secure" not in session_cookie_header(session)
    assert allowed_origins("127.0.0.1", 8765) == ("http://127.0.0.1:8765",)
    assert allowed_origins("::1", 8765) == ("http://[::1]:8765",)
    assert allowed_origins("example.com", 8765) == ()

    headers = {
        "Host": "127.0.0.1:8765",
        "Origin": "http://127.0.0.1:8765",
        "Sec-Fetch-Site": "same-origin",
        "Content-Type": "application/x-www-form-urlencoded",
    }
    assert check_write_request(
        headers, host="127.0.0.1", port=8765, csrf_hash=hash_token(csrf), csrf_token=csrf, body_bytes=10
    ) is None
    assert check_write_request(
        headers, host="127.0.0.1", port=8765, csrf_hash=hash_token(csrf), csrf_token="bad", body_bytes=10
    ) == "invalid_csrf"
    assert check_write_request(
        {**headers, "Origin": "http://evil.example"},
        host="127.0.0.1",
        port=8765,
        csrf_hash=hash_token(csrf),
        csrf_token=csrf,
        body_bytes=10,
    ) == "invalid_origin"
    assert check_write_request(
        headers, host="127.0.0.1", port=8765, csrf_hash=hash_token(csrf), csrf_token=csrf, body_bytes=65537
    ) == "body_too_large"

    rotated = store.rotate_csrf(session)
    assert rotated and rotated != csrf
    store.delete_session(session)
    assert store.validate_session(session) is None


def test_persistent_session_cookie_lifetime_and_expiry(store):
    now = datetime(2026, 1, 1, tzinfo=UTC)
    session, _ = store.create_session(now=now)
    header = session_cookie_header(session)
    assert "HttpOnly" in header
    assert "SameSite=Strict" in header
    assert "Path=/" in header
    assert "Max-Age=2592000" in header
    assert "Secure" not in header
    secure_header = session_cookie_header(session, secure=True)
    assert "; Secure" in secure_header
    assert store.validate_session(session, now=now + timedelta(days=29)) is not None
    assert store.validate_session(session, now=now + timedelta(days=30, seconds=1)) is None


def test_high_risk_approval_requires_reauth_and_phrase(store, monkeypatch):
    kind = "test.high"
    monkeypatch.setitem(
        WRITE_OPERATIONS,
        kind,
        OperationSpec(
            kind=kind,
            risk="high",
            fields={"note": FieldSpec("str", required=True, max_length=100)},
            store="study",
            core_method="none",
            requires_reauth=True,
        ),
    )
    session = session_hash()
    operation = store.create_operation(kind, {"note": "確認"}, session)
    store.save_preview(
        operation.id, session, operation.payload_hash, {"summary": "高リスク"}, hash_payload({"x": 1})
    )
    with pytest.raises(AuthenticationError):
        store.approve(operation.id, session, operation.payload_hash)
    phrase = store.set_confirm_phrase(operation.id, session)
    with pytest.raises(AuthenticationError):
        store.approve(
            operation.id,
            session,
            operation.payload_hash,
            confirm_phrase_value="WRONG123",
            reauthenticated=True,
        )
    result, _ = store.approve(
        operation.id,
        session,
        operation.payload_hash,
        confirm_phrase_value=phrase,
        reauthenticated=True,
    )
    assert result.status == "APPROVED"


def test_writes_are_not_exposed_over_http(settings):
    status, _, _ = dispatch(settings, "/write")
    assert status == 404

    gui = create_server(settings, "127.0.0.1", 0)
    thread = threading.Thread(target=gui.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = gui.server_address[:2]
        connection = http.client.HTTPConnection(host, port, timeout=5)
        try:
            connection.request("POST", "/write/preview", body="", headers={"Host": f"{host}:{port}"})
            response = connection.getresponse()
            assert response.status == 405
            assert response.getheader("Allow") == "GET, HEAD"
            response.read()
        finally:
            connection.close()
    finally:
        gui.shutdown()
        gui.server_close()
        thread.join(timeout=5)
