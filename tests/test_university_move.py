from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.gui_write import AuthenticationError, WriteError
from ryotaos.cli import main
from services.approval_flow import ApprovalError, ApprovalFlow
from services.university_move import (
    DEFAULT_MOVE_SESSION,
    UniversityMoveError,
    approve_and_execute_moves,
    approve_move_request,
    build_move_preview,
    create_move_request,
    execute_move_request,
)
from services.university_organization import load_saved_plan
from tests.test_university_organization import prepare_fixture, snapshot


def _sources_snapshot(settings) -> dict:
    legacy = settings.data_root / "university"
    return {
        "university": snapshot(settings.university_root),
        "downloads": snapshot(settings.downloads_dir),
        "legacy": snapshot(legacy) if legacy.exists() else {},
    }


def _config(settings) -> Path:
    path = settings.data_root.parent / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "data_root": str(settings.data_root),
                "university_root": str(settings.university_root),
                "downloads_dir": str(settings.downloads_dir),
                "log_file": str(settings.log_file),
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return path


def test_move_preview_is_read_only_and_fingerprinted(tmp_path):
    settings = prepare_fixture(tmp_path)
    before = _sources_snapshot(settings)
    preview = build_move_preview(settings)

    assert preview["read_only"] is True
    assert preview["executed"] is False
    assert preview["move_count"] == len(preview["moves"])
    assert preview["move_count"] >= 1
    assert len(preview["plan_hash"]) == 64
    assert build_move_preview(settings)["plan_hash"] == preview["plan_hash"]
    assert all(item["proposed_filename"] for item in preview["moves"])
    assert all("action" not in item for item in preview["moves"])
    names = {item["original_filename"] for item in preview["moves"]}
    sources = {item["source_root"] + ":" + item["relative_source"] for item in preview["moves"]}
    assert "Tp11-2020-2.mp4" not in names
    assert "downloads:Tp11-2020-1.m4a" not in sources
    assert "legacy:operating_system/audio/Tp11-2020-1.m4a" in sources
    assert preview["review_count"] > 0
    assert preview["skip_duplicate_count"] > 0
    assert _sources_snapshot(settings) == before


def test_move_request_needs_reauth_confirm_phrase_and_token(tmp_path):
    settings = prepare_fixture(tmp_path)
    before = _sources_snapshot(settings)
    detail = create_move_request(settings)
    operation_id = detail["operation_id"]

    assert detail["operation"]["kind"] == "university.move"
    assert detail["operation"]["risk"] == "high"
    assert detail["operation"]["status"] == "PREVIEWED"
    assert detail["requires_reauth"] is True
    assert detail["confirm_phrase_required"] is True
    assert len(detail["confirm_phrase"]) == 8
    target = detail["operation"]["preview"]["target"]
    assert target["type"] == "university_move"
    assert target["move_count"] == detail["move_count"]
    assert target["plan_hash"] == detail["plan_hash"]
    assert _sources_snapshot(settings) == before

    with pytest.raises(UniversityMoveError):
        approve_move_request(
            settings, operation_id, detail["confirm_phrase"], reauthenticated=False
        )
    with pytest.raises(AuthenticationError):
        approve_move_request(
            settings, operation_id, "WRONG123", reauthenticated=True
        )
    with pytest.raises(UniversityMoveError):
        approve_move_request(settings, operation_id, "", reauthenticated=True)

    approved = approve_move_request(
        settings, operation_id, detail["confirm_phrase"], reauthenticated=True
    )
    assert approved["operation"]["status"] == "APPROVED"
    assert _sources_snapshot(settings) == before

    preview = build_move_preview(settings)
    result = execute_move_request(settings, operation_id, approved["approval_token"])
    assert result["status"] == "SUCCEEDED"
    assert result["result"]["files_changed"] is True
    assert result["result"]["domain_db_changed"] is False
    written = result["result"]["written"]
    assert written["moved_count"] == preview["move_count"]
    assert written["executed"] is True
    assert written["read_only"] is False
    assert written["reports_refreshed"] is True
    assert Path(written["journal"]).exists()

    for move in preview["moves"]:
        source = Path(move["source"])
        destination = Path(move["destination"])
        assert not source.exists()
        assert destination.exists()
        assert destination.name == move["proposed_filename"]

    conflict = settings.university_root / "既存" / "OS" / "lectures" / "Tp11-2020-2.mp4"
    assert conflict.read_bytes() == b"existing-different"
    assert (settings.downloads_dir / "Tp11-2020-2.mp4").exists()
    assert (settings.downloads_dir / "Tp11-2020-1.m4a").exists()
    journal = Path(written["journal"]).read_text(encoding="utf-8").splitlines()
    events = [json.loads(line)["event"] for line in journal]
    assert events[0] == "run_started"
    assert events[-1] == "run_completed"
    assert events.count("file_moved") == preview["move_count"]
    refreshed = load_saved_plan(settings)
    assert refreshed is not None
    assert refreshed["counts"]["move"] < preview["move_count"]

    with pytest.raises(ApprovalError):
        execute_move_request(settings, operation_id, approved["approval_token"])


def test_dry_run_approval_never_moves_files(tmp_path):
    settings = prepare_fixture(tmp_path)
    before = _sources_snapshot(settings)
    flow = ApprovalFlow(settings, dry_run=True)
    detail = create_move_request(settings, flow=flow)
    operation_id = detail["operation_id"]
    approved, token = flow.approve(
        operation_id,
        DEFAULT_MOVE_SESSION,
        detail["operation"]["payload_hash"],
        confirm_phrase_value=detail["confirm_phrase"],
        reauthenticated=True,
    )
    assert approved["status"] == "APPROVED"
    result = flow.execute(
        operation_id,
        DEFAULT_MOVE_SESSION,
        detail["operation"]["payload_hash"],
        token,
    )
    assert result["status"] == "SUCCEEDED"
    assert result["result"]["dry_run"] is True
    assert result["result"]["domain_db_changed"] is False
    assert _sources_snapshot(settings) == before


def test_changed_source_or_destination_blocks_execution(tmp_path):
    settings = prepare_fixture(tmp_path)
    preview = build_move_preview(settings)
    detail = create_move_request(settings)
    approved = approve_move_request(
        settings,
        detail["operation_id"],
        detail["confirm_phrase"],
        reauthenticated=True,
    )
    moved = preview["moves"][0]
    source = Path(moved["source"])
    source.write_bytes(b"changed-after-approval")

    result = execute_move_request(
        settings, detail["operation_id"], approved["approval_token"]
    )
    assert result["status"] == "FAILED"
    assert "計画が変更されました" in result["error"]
    assert source.exists()
    assert not Path(moved["destination"]).exists()


def test_destination_conflict_after_request_is_not_overwritten(tmp_path):
    settings = prepare_fixture(tmp_path)
    preview = build_move_preview(settings)
    moved = preview["moves"][0]
    destination = Path(moved["destination"])
    detail = create_move_request(settings)
    approved = approve_move_request(
        settings,
        detail["operation_id"],
        detail["confirm_phrase"],
        reauthenticated=True,
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(b"already-here")

    result = execute_move_request(
        settings, detail["operation_id"], approved["approval_token"]
    )
    assert result["status"] == "FAILED"
    assert "計画が変更されました" in result["error"]
    assert destination.read_bytes() == b"already-here"
    assert Path(moved["source"]).exists()


def test_other_write_mode_cannot_execute_university_move(tmp_path):
    settings = prepare_fixture(tmp_path)
    detail = create_move_request(settings)
    approved = approve_move_request(
        settings,
        detail["operation_id"],
        detail["confirm_phrase"],
        reauthenticated=True,
    )
    other = ApprovalFlow(settings, dry_run=False, domain_write=True)
    with pytest.raises(ApprovalError):
        other.execute(
            detail["operation_id"],
            DEFAULT_MOVE_SESSION,
            detail["operation"]["payload_hash"],
            approved["approval_token"],
        )
    with pytest.raises(ApprovalError):
        execute_move_request(settings, detail["operation_id"], "wrong-token")

    result = execute_move_request(
        settings, detail["operation_id"], approved["approval_token"]
    )
    assert result["status"] == "SUCCEEDED"


def test_mid_batch_failure_rolls_back_moved_files(tmp_path, monkeypatch):
    settings = prepare_fixture(tmp_path)
    preview = build_move_preview(settings)
    assert preview["move_count"] >= 2
    before = _sources_snapshot(settings)
    detail = create_move_request(settings)
    approved = approve_move_request(
        settings,
        detail["operation_id"],
        detail["confirm_phrase"],
        reauthenticated=True,
    )

    import services.university_move as move_module

    original = move_module._move_no_overwrite
    calls = {"count": 0}

    def flaky(source, destination, sha256):
        calls["count"] += 1
        if calls["count"] == 2:
            raise OSError("simulated failure")
        return original(source, destination, sha256)

    monkeypatch.setattr(move_module, "_move_no_overwrite", flaky)
    result = execute_move_request(
        settings, detail["operation_id"], approved["approval_token"]
    )
    assert result["status"] == "FAILED"
    assert "ロールバック" in result["error"]
    assert calls["count"] >= 3
    assert _sources_snapshot(settings) == before
    journal_path = settings.data_root / "university_organization" / "move_journal.jsonl"
    events = [
        json.loads(line)
        for line in journal_path.read_text(encoding="utf-8").splitlines()
    ]
    assert any(
        event["event"] == "rollback_attempted" and event["ok"] is True
        for event in events
    )


def test_move_request_rejects_changed_plan_before_approval(tmp_path):
    settings = prepare_fixture(tmp_path)
    preview = build_move_preview(settings)
    detail = create_move_request(settings)
    Path(preview["moves"][0]["source"]).write_bytes(b"changed-before-approval")
    with pytest.raises(UniversityMoveError):
        approve_move_request(
            settings,
            detail["operation_id"],
            detail["confirm_phrase"],
            reauthenticated=True,
        )


def test_cli_move_preview_request_and_approve(tmp_path, capsys):
    settings = prepare_fixture(tmp_path)
    config = _config(settings)
    before = _sources_snapshot(settings)

    code = main(["--settings", str(config), "university", "move", "--json"])
    assert code == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["read_only"] is True
    assert preview["move_count"] >= 1
    assert _sources_snapshot(settings) == before

    code = main(["--settings", str(config), "university", "move-request", "--json"])
    assert code == 0
    request = json.loads(capsys.readouterr().out)
    assert request["operation"]["kind"] == "university.move"
    assert request["confirm_phrase"]
    assert _sources_snapshot(settings) == before

    operation_id = request["operation_id"]
    code = main(
        [
            "--settings",
            str(config),
            "university",
            "move-approve",
            operation_id,
            "--confirm-phrase",
            request["confirm_phrase"],
            "--confirm",
        ]
    )
    assert code == 2
    assert "--reauth" in capsys.readouterr().err

    code = main(
        [
            "--settings",
            str(config),
            "university",
            "move-approve",
            operation_id,
            "--confirm-phrase",
            request["confirm_phrase"],
            "--reauth",
            "--confirm",
            "--json",
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["operation_status"] == "SUCCEEDED"
    assert payload["execution"]["result"]["written"]["moved_count"] == preview["move_count"]
    assert all(not Path(move["source"]).exists() for move in preview["moves"])
    assert all(Path(move["destination"]).exists() for move in preview["moves"])


def test_cli_move_approve_requires_confirm_and_handles_failure(tmp_path, capsys):
    settings = prepare_fixture(tmp_path)
    config = _config(settings)
    code = main(["--settings", str(config), "university", "move-request", "--json"])
    assert code == 0
    request = json.loads(capsys.readouterr().out)

    code = main(
        [
            "--settings",
            str(config),
            "university",
            "move-approve",
            request["operation_id"],
            "--confirm-phrase",
            request["confirm_phrase"],
            "--reauth",
        ]
    )
    assert code == 2
    assert "--confirm" in capsys.readouterr().err

    code = main(
        [
            "--settings",
            str(config),
            "university",
            "move-approve",
            request["operation_id"],
            "--confirm-phrase",
            request["confirm_phrase"],
            "--reauth",
            "--confirm",
            "--approve-only",
            "--json",
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["approved"] is True
    assert payload["executed"] is False
    assert payload["operation"]["status"] == "APPROVED"


def test_approve_and_execute_helper_returns_status(tmp_path):
    settings = prepare_fixture(tmp_path)
    detail = create_move_request(settings)
    result = approve_and_execute_moves(
        settings,
        detail["operation_id"],
        detail["confirm_phrase"],
        reauthenticated=True,
    )
    assert result["operation_status"] == "SUCCEEDED"
    assert result["approval_token_consumed"] is True


def test_rejected_or_expired_confirmation_cannot_execute(tmp_path):
    settings = prepare_fixture(tmp_path)
    detail = create_move_request(settings)
    flow = ApprovalFlow(settings, store=None, dry_run=True)
    flow.store.cancel(
        detail["operation_id"], DEFAULT_MOVE_SESSION
    )
    with pytest.raises(WriteError):
        approve_move_request(
            settings,
            detail["operation_id"],
            detail["confirm_phrase"],
            reauthenticated=True,
        )


def test_gui_university_write_flow(tmp_path):
    import threading

    from services.gui_server import create_server
    from tests.test_approval_workflow import Client

    settings = prepare_fixture(tmp_path)
    preview = build_move_preview(settings)
    flow = ApprovalFlow(settings, dry_run=False, university_write=True)
    gui = create_server(settings, "127.0.0.1", 0, approval_flow=flow)
    thread = threading.Thread(target=gui.serve_forever, daemon=True)
    thread.start()
    try:
        client = Client(gui)
        token = (settings.data_root / "gui_auth_token").read_text(encoding="utf-8").strip()
        csrf = client.login(token)

        status, _, raw = client.request("GET", "/write/university")
        assert status == 200
        data = json.loads(raw)
        assert data["write_mode"] == "university_write"
        assert data["preview"]["move_count"] == preview["move_count"]

        status, _, raw = client.request(
            "POST", "/write/university/request", {"csrf_token": csrf}
        )
        assert status == 201
        request = json.loads(raw)
        operation_id = request["operation_id"]
        assert request["operation"]["risk"] == "high"

        status, _, raw = client.request(
            "POST",
            f"/write/operations/{operation_id}/approve",
            {
                "csrf_token": csrf,
                "confirm_phrase": request["confirm_phrase"],
                "reauth": "1",
            },
        )
        assert status == 200
        assert json.loads(raw)["status"] == "APPROVED"

        status, _, raw = client.request(
            "POST",
            f"/write/operations/{operation_id}/execute",
            {"csrf_token": csrf},
        )
        assert status == 200
        result = json.loads(raw)
        assert result["status"] == "SUCCEEDED"
        assert result["result"]["files_changed"] is True
        assert all(Path(move["destination"]).exists() for move in preview["moves"])
        assert all(not Path(move["source"]).exists() for move in preview["moves"])
    finally:
        gui.shutdown()
        gui.server_close()
        thread.join(timeout=5)


def test_expired_approval_token_is_rejected_without_moving(tmp_path):
    import sqlite3
    from datetime import UTC, datetime, timedelta

    settings = prepare_fixture(tmp_path)
    before = _sources_snapshot(settings)
    detail = create_move_request(settings)
    approved = approve_move_request(
        settings,
        detail["operation_id"],
        detail["confirm_phrase"],
        reauthenticated=True,
    )
    db = settings.data_root / "gui_operations.db"
    expired = (datetime.now(UTC) - timedelta(minutes=1)).isoformat(timespec="seconds")
    with sqlite3.connect(db) as connection:
        connection.execute(
            "UPDATE gui_operations SET approval_expires_at = ?, expires_at = ? WHERE id = ?",
            (expired, expired, detail["operation_id"]),
        )
    with pytest.raises(ApprovalError):
        execute_move_request(
            settings, detail["operation_id"], approved["approval_token"]
        )
    assert _sources_snapshot(settings) == before


def test_concurrent_execute_of_same_token_moves_only_once(tmp_path):
    import threading

    settings = prepare_fixture(tmp_path)
    preview = build_move_preview(settings)
    detail = create_move_request(settings)
    approved = approve_move_request(
        settings,
        detail["operation_id"],
        detail["confirm_phrase"],
        reauthenticated=True,
    )
    outcomes: list[str] = []
    barrier = threading.Barrier(2)

    def worker():
        barrier.wait(timeout=5)
        try:
            result = execute_move_request(
                settings, detail["operation_id"], approved["approval_token"]
            )
            outcomes.append(str(result.get("status")))
        except ApprovalError:
            outcomes.append("REJECTED")

    threads = [threading.Thread(target=worker), threading.Thread(target=worker)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert sorted(outcomes) == ["REJECTED", "SUCCEEDED"]
    assert all(Path(move["destination"]).exists() for move in preview["moves"])
    assert all(not Path(move["source"]).exists() for move in preview["moves"])
