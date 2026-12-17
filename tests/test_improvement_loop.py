from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from core.config import Settings
from core.focus import FocusStore
from core.gui_write import hash_token
from core.improvement_loop import (
    ImprovementError,
    ImprovementStore,
    generate_proposals,
    list_proposals,
)
from ryotaos.improvement_cli import run_improvement
from services.approval_flow import ApprovalError, ApprovalFlow

TODAY = "2026-12-17"


def settings(tmp_path):
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


def _add_focus_data(root):
    focus = FocusStore(root / "focus.db")
    for offset in range(5):
        day = 12 + offset
        if day == 16:
            day = 17
        session = focus.start_session(
            f"topic{offset}",
            45,
            started_on=f"2026-12-{day:02d}",
            started_at=f"2026-12-{day:02d}T09:00:00+09:00",
        )
        focus.add_interruption(
            "通知",
            category="notification",
            occurred_at=session.started_at.replace("09:00", "09:10"),
        )
        focus.end_session(
            actual_minutes=30,
            ended_at=session.started_at.replace("09:00", "09:30"),
        )
    return focus


def _session_hash(flow):
    session_id, _ = flow.store.create_session()
    return hash_token(session_id)


def _run_approved(flow, kind, payload, session_hash):
    detail = flow.create(kind, payload, session_hash)
    operation = detail["operation"]
    _, token = flow.approve(operation["id"], session_hash, operation["payload_hash"])
    return flow.execute(
        operation["id"], session_hash, operation["payload_hash"], token
    )


def test_generate_requires_evidence_and_deduplicates(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()
    _add_focus_data(cfg.data_root)
    result = generate_proposals(cfg.data_root, days=14, today=TODAY)
    assert result["created"]
    keys = {item["target_metric"] for item in result["created"]}
    assert "interruptions_per_session" in keys
    assert "focus_minutes" in keys
    for proposal in result["created"]:
        assert proposal["status"] == "PROPOSED"
        assert proposal["evidence"]
        assert proposal["proposal_id"].startswith("imp-")
    second = generate_proposals(cfg.data_root, days=14, today=TODAY)
    assert second["created"] == []
    assert len(second["existing"]) == len(result["created"])
    assert len(list_proposals(cfg.data_root)) == len(result["created"])


def test_no_data_generates_no_proposal(tmp_path):
    result = generate_proposals(tmp_path, days=14, today=TODAY)
    assert result["created"] == []
    assert result["insufficient_data"] is True
    assert list_proposals(tmp_path) == []


def test_accept_reject_update_require_approval_and_prevent_replay(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()
    _add_focus_data(cfg.data_root)
    generated = generate_proposals(cfg.data_root, days=14, today=TODAY)
    accept_id = generated["created"][0]["proposal_id"]
    reject_id = generated["created"][1]["proposal_id"]
    update_id = accept_id

    flow = ApprovalFlow(cfg, dry_run=False, improvement_write=True)
    session_hash = _session_hash(flow)

    accepted = _run_approved(
        flow,
        "improvement.proposal.accept",
        {"proposal_id": accept_id, "note": "試す"},
        session_hash,
    )
    assert accepted["status"] == "SUCCEEDED"
    store = ImprovementStore(cfg.data_root / "improvement.db")
    assert store.get(accept_id)["status"] == "ACCEPTED"
    assert store.get(accept_id)["decision_note"] == "試す"

    rejected = _run_approved(
        flow,
        "improvement.proposal.reject",
        {"proposal_id": reject_id, "note": "今は不要"},
        session_hash,
    )
    assert rejected["status"] == "SUCCEEDED"
    assert store.get(reject_id)["status"] == "REJECTED"

    updated = _run_approved(
        flow,
        "improvement.proposal.update",
        {"proposal_id": update_id, "title": "更新後の提案", "note": "表現を修正"},
        session_hash,
    )
    assert updated["status"] == "SUCCEEDED"
    assert store.get(update_id)["title"] == "更新後の提案"

    invalid = _run_approved(
        flow,
        "improvement.proposal.accept",
        {"proposal_id": reject_id},
        session_hash,
    )
    assert invalid["status"] == "FAILED"
    assert store.get(reject_id)["status"] == "REJECTED"

    detail = flow.create(
        "improvement.proposal.reject", {"proposal_id": reject_id}, session_hash
    )
    operation = detail["operation"]
    _, token = flow.approve(operation["id"], session_hash, operation["payload_hash"])
    first = flow.execute(operation["id"], session_hash, operation["payload_hash"], token)
    assert first["status"] == "FAILED"
    with pytest.raises(ApprovalError):
        flow.execute(operation["id"], session_hash, operation["payload_hash"], token)


def test_dry_run_does_not_change_proposal(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()
    _add_focus_data(cfg.data_root)
    proposal_id = generate_proposals(cfg.data_root, days=14, today=TODAY)["created"][0][
        "proposal_id"
    ]
    before = hashlib.sha256((cfg.data_root / "improvement.db").read_bytes()).hexdigest()
    flow = ApprovalFlow(cfg)
    session_hash = _session_hash(flow)
    result = _run_approved(
        flow,
        "improvement.proposal.accept",
        {"proposal_id": proposal_id},
        session_hash,
    )
    assert result["status"] == "SUCCEEDED"
    assert result["result"]["dry_run"] is True
    assert result["result"]["domain_db_changed"] is False
    after = hashlib.sha256((cfg.data_root / "improvement.db").read_bytes()).hexdigest()
    assert before == after
    assert ImprovementStore(cfg.data_root / "improvement.db").get(proposal_id)["status"] == "PROPOSED"


def test_focus_write_mode_rejects_improvement_operations(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()
    _add_focus_data(cfg.data_root)
    proposal_id = generate_proposals(cfg.data_root, days=14, today=TODAY)["created"][0][
        "proposal_id"
    ]
    flow = ApprovalFlow(cfg, dry_run=False, focus_write=True)
    session_hash = _session_hash(flow)
    detail = flow.create(
        "improvement.proposal.accept", {"proposal_id": proposal_id}, session_hash
    )
    operation = detail["operation"]
    _, token = flow.approve(operation["id"], session_hash, operation["payload_hash"])
    with pytest.raises(ApprovalError, match="改善提案の操作のみ"):
        flow.execute(operation["id"], session_hash, operation["payload_hash"], token)


def test_store_rejects_invalid_transitions_and_missing_readonly(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()
    _add_focus_data(cfg.data_root)
    proposal_id = generate_proposals(cfg.data_root, days=14, today=TODAY)["created"][0][
        "proposal_id"
    ]
    store = ImprovementStore(cfg.data_root / "improvement.db")
    store.reject(proposal_id)
    with pytest.raises(ImprovementError):
        store.accept(proposal_id)
    with pytest.raises(ImprovementError):
        store.update(proposal_id, title="変更不可")
    with pytest.raises(ImprovementError):
        ImprovementStore(cfg.data_root / "missing.db", readonly=True)


def test_cli_generate_and_list_json(tmp_path, capsys):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()
    _add_focus_data(cfg.data_root)
    args = SimpleNamespace(
        improvement_command="generate", days=14, today=TODAY, json=True
    )
    assert run_improvement(args, cfg) == 0
    generated = json.loads(capsys.readouterr().out)
    assert generated["created"]
    listing = SimpleNamespace(
        improvement_command="list", status="PROPOSED", json=True
    )
    assert run_improvement(listing, cfg) == 0
    proposals = json.loads(capsys.readouterr().out)
    assert len(proposals) == len(generated["created"])
    show = SimpleNamespace(
        improvement_command="show",
        proposal_id=proposals[0]["proposal_id"],
        json=True,
    )
    assert run_improvement(show, cfg) == 0
    assert json.loads(capsys.readouterr().out)["proposal_id"] == proposals[0]["proposal_id"]
