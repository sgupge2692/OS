from __future__ import annotations

import hashlib
import json
from contextlib import redirect_stdout
from io import StringIO
from types import SimpleNamespace

import pytest

from core.adaptive_planning import (
    generate_plan_adjustments,
    list_plan_adjustments,
)
from core.config import Settings
from core.fitness import FitnessStore
from core.focus import FocusStore
from core.gui_write import hash_token
from core.improvement_loop import ImprovementStore
from core.study import StudyStore
from ryotaos.improvement_cli import run_improvement
from services.approval_flow import ApprovalError, ApprovalFlow
from skills.university.study_planner import create_plan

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


def _seed_days(root, days, *, minutes, pages):
    focus = FocusStore(root / "focus.db")
    study = StudyStore(root / "study.db")
    fitness = FitnessStore(root / "fitness.db")
    for day in days:
        session = focus.start_session(
            "学習", 45, started_on=day, started_at=f"{day}T09:00:00+09:00"
        )
        focus.add_interruption(
            "通知", category="notification", occurred_at=f"{day}T09:05:00+09:00"
        )
        focus.end_session(
            session.id,
            actual_minutes=minutes,
            ended_at=f"{day}T09:{minutes:02d}:00+09:00",
        )
        focus.reflect_session("振り返り", rating=3, session_id=session.id)
        study.add_session(
            studied_on=day, course="OS", minutes=minutes, start_page=1, end_page=1 + pages
        )
        fitness.log_wellness(logged_on=day, sleep_hours=7, fatigue=4)


def _evaluated_focus_experiment(root):
    _seed_days(
        root,
        ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"],
        minutes=30,
        pages=5,
    )
    _seed_days(
        root,
        ["2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"],
        minutes=45,
        pages=8,
    )
    store = ImprovementStore(root / "improvement.db")
    proposal, _ = store.create_proposal(
        title="集中時間を伸ばす",
        description="45分の集中を試す",
        target_metric="focus_minutes",
        baseline=30,
        proposed_change="45分集中して10分休憩する",
        expected_direction="increase",
        evidence=["計測済みの集中時間"],
        confidence="low",
        source_key="adaptive-test",
    )
    store.accept(proposal["proposal_id"])
    experiment = store.start_experiment(
        proposal["proposal_id"], duration_days=7, started_on="2026-12-08"
    )
    store.finish_experiment(experiment["experiment_id"], ended_on="2026-12-14")
    store.evaluate_experiment(experiment["experiment_id"])
    return experiment["experiment_id"], proposal["proposal_id"]


def _active_plan(root, *, daily_minutes=60):
    study = StudyStore(root / "study.db")
    result = create_plan(
        study,
        course="OS",
        start_page=1,
        end_page=100,
        exam_on="2027-01-15",
        from_date=TODAY,
        daily_minutes=daily_minutes,
        today=TODAY,
    )
    return result["plan"]


def _session_hash(flow):
    session_id, _ = flow.store.create_session()
    return hash_token(session_id)


def _run_approved(flow, kind, payload, session_hash):
    operation = flow.create(kind, payload, session_hash)["operation"]
    _, token = flow.approve(operation["id"], session_hash, operation["payload_hash"])
    return flow.execute(operation["id"], session_hash, operation["payload_hash"], token)


def test_generate_creates_small_pending_adjustment_without_changing_plan(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()
    experiment_id, proposal_id = _evaluated_focus_experiment(cfg.data_root)
    plan = _active_plan(cfg.data_root, daily_minutes=60)

    result = generate_plan_adjustments(cfg.data_root, today=TODAY)
    assert len(result["created"]) == 1
    adjustment = result["created"][0]
    assert adjustment["status"] == "PROPOSED"
    assert adjustment["experiment_id"] == experiment_id
    assert adjustment["proposal_id"] == proposal_id
    assert adjustment["plan_id"] == plan["id"]
    assert adjustment["before"]["daily_minutes"] == 60
    assert adjustment["after"]["daily_minutes"] == 66
    assert adjustment["after"]["step_minutes"] == 6
    assert "因果関係の証明ではありません" in adjustment["reason"]

    study = StudyStore(cfg.data_root / "study.db", readonly=True)
    assert study.get_plan(plan["id"]).daily_minutes == 60
    assert len(study.list_plans(active_only=True)) == 1

    second = generate_plan_adjustments(cfg.data_root, today=TODAY)
    assert second["created"] == []
    assert len(second["existing"]) == 1
    assert len(list_plan_adjustments(cfg.data_root)) == 1


def test_generate_skips_unknown_and_caps_increase(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()
    store = ImprovementStore(cfg.data_root / "improvement.db")
    proposal, _ = store.create_proposal(
        title="未検証",
        description="",
        target_metric="focus_minutes",
        baseline=None,
        proposed_change="試す",
        expected_direction="increase",
        evidence=["根拠"],
        source_key="unknown-effect",
    )
    store.accept(proposal["proposal_id"])
    experiment = store.start_experiment(
        proposal["proposal_id"], duration_days=7, started_on="2026-11-08"
    )
    store.finish_experiment(experiment["experiment_id"], ended_on="2026-11-14")
    store.evaluate_experiment(experiment["experiment_id"])
    _active_plan(cfg.data_root, daily_minutes=60)

    result = generate_plan_adjustments(cfg.data_root, today=TODAY)
    assert result["created"] == []
    assert result["skipped"]

    cfg2 = settings(tmp_path / "second")
    cfg2.data_root.mkdir(parents=True)
    _evaluated_focus_experiment(cfg2.data_root)
    _active_plan(cfg2.data_root, daily_minutes=180)
    capped = generate_plan_adjustments(cfg2.data_root, today=TODAY)
    assert capped["created"] == []
    assert "上限" in capped["skipped"][0]["reason"]


def test_apply_requires_approval_and_creates_new_plan_revision(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()
    _evaluated_focus_experiment(cfg.data_root)
    plan = _active_plan(cfg.data_root, daily_minutes=60)
    adjustment = generate_plan_adjustments(cfg.data_root, today=TODAY)["created"][0]

    dry_flow = ApprovalFlow(cfg)
    dry_hash = _session_hash(dry_flow)
    dry_result = _run_approved(
        dry_flow,
        "improvement.plan.apply",
        {"adjustment_id": adjustment["adjustment_id"], "today": TODAY},
        dry_hash,
    )
    assert dry_result["status"] == "SUCCEEDED"
    study = StudyStore(cfg.data_root / "study.db", readonly=True)
    assert study.get_plan(plan["id"]).status == "active"
    assert list_plan_adjustments(cfg.data_root)[0]["status"] == "PROPOSED"

    flow = ApprovalFlow(cfg, dry_run=False, improvement_write=True)
    session_hash = _session_hash(flow)
    detail = flow.create(
        "improvement.plan.apply",
        {"adjustment_id": adjustment["adjustment_id"], "today": TODAY},
        session_hash,
    )
    operation = detail["operation"]
    _, token = flow.approve(operation["id"], session_hash, operation["payload_hash"])
    applied = flow.execute(
        operation["id"], session_hash, operation["payload_hash"], token
    )
    assert applied["status"] == "SUCCEEDED"
    written = applied["result"]["written"]
    assert written["adjustment"]["status"] == "APPLIED"
    assert written["adjustment"]["after"]["plan"]["daily_minutes"] == 66
    assert written["adjustment"]["after"]["plan"]["revision"] == 2
    assert written["plan"]["daily_minutes"] == 66

    study = StudyStore(cfg.data_root / "study.db", readonly=True)
    old_plan = study.get_plan(plan["id"])
    new_plan = study.get_plan(written["plan"]["id"])
    assert old_plan.status == "superseded"
    assert new_plan.status == "active"
    assert new_plan.daily_minutes == 66
    assert new_plan.revision == old_plan.revision + 1
    assert new_plan.parent_id == old_plan.id

    with pytest.raises(ApprovalError):
        flow.execute(operation["id"], session_hash, operation["payload_hash"], token)

    args = SimpleNamespace(
        improvement_command="plan-adjustments", status=None, json=True
    )
    buffer = StringIO()
    with redirect_stdout(buffer):
        assert run_improvement(args, cfg) == 0
    assert json.loads(buffer.getvalue())[0]["status"] == "APPLIED"


def test_reject_and_stale_plan_revalidation(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()
    _evaluated_focus_experiment(cfg.data_root)
    plan = _active_plan(cfg.data_root, daily_minutes=60)
    adjustment = generate_plan_adjustments(cfg.data_root, today=TODAY)["created"][0]

    study = StudyStore(cfg.data_root / "study.db")
    from skills.university.study_planner import replan

    replan(study, plan_id=plan["id"], daily_minutes=70, today=TODAY)
    flow = ApprovalFlow(cfg, dry_run=False, improvement_write=True)
    session_hash = _session_hash(flow)
    stale = _run_approved(
        flow,
        "improvement.plan.apply",
        {"adjustment_id": adjustment["adjustment_id"], "today": TODAY},
        session_hash,
    )
    assert stale["status"] == "FAILED"
    assert "再プレビュー" in stale["error"]
    assert list_plan_adjustments(cfg.data_root)[0]["status"] == "PROPOSED"

    rejected = _run_approved(
        flow,
        "improvement.plan.reject",
        {"adjustment_id": adjustment["adjustment_id"], "note": "今週は変更しない"},
        session_hash,
    )
    assert rejected["status"] == "SUCCEEDED"
    stored = list_plan_adjustments(cfg.data_root)[0]
    assert stored["status"] == "REJECTED"
    assert stored["decision_note"] == "今週は変更しない"

    before_hash = hashlib.sha256((cfg.data_root / "study.db").read_bytes()).hexdigest()
    again = _run_approved(
        flow,
        "improvement.plan.apply",
        {"adjustment_id": adjustment["adjustment_id"], "today": TODAY},
        session_hash,
    )
    assert again["status"] == "FAILED"
    assert hashlib.sha256((cfg.data_root / "study.db").read_bytes()).hexdigest() == before_hash
