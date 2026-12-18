from __future__ import annotations

import hashlib
from contextlib import redirect_stdout
from datetime import date
from io import StringIO
from types import SimpleNamespace

import pytest

from agents.explain import explain_result
from agents.main_agent import MainAgent
from core.adaptive_planning import generate_plan_adjustments
from core.config import Settings
from core.fitness import FitnessStore
from core.focus import FocusStore
from core.gui_write import hash_token
from core.improvement_loop import (
    ImprovementStore,
    generate_proposals,
    list_experiments,
    list_proposals,
)
from core.study import StudyStore
from ryotaos.improvement_cli import run_improvement
from services.approval_flow import ApprovalError, ApprovalFlow
from services.gui_server import render_assistant
from skills.registry import build_registry
from skills.university.study_planner import create_plan


def settings(tmp_path):
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


def _hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _seed_days(root, days, *, minutes, pages, interruptions=0):
    focus = FocusStore(root / "focus.db")
    study = StudyStore(root / "study.db")
    fitness = FitnessStore(root / "fitness.db")
    for day in days:
        session = focus.start_session(
            "学習", 45, started_on=day, started_at=f"{day}T09:00:00+09:00"
        )
        for _ in range(interruptions):
            focus.add_interruption(
                "通知",
                category="notification",
                occurred_at=f"{day}T09:05:00+09:00",
            )
        focus.end_session(
            session.id,
            actual_minutes=minutes,
            ended_at=f"{day}T09:{minutes:02d}:00+09:00",
        )
        focus.reflect_session("振り返り", rating=3, session_id=session.id)
        study.add_session(
            studied_on=day,
            course="OS",
            minutes=minutes,
            start_page=1,
            end_page=1 + pages,
        )
        fitness.log_wellness(logged_on=day, sleep_hours=7, fatigue=4)


def _session_hash(flow):
    session_id, _ = flow.store.create_session()
    return hash_token(session_id)


def _run_approved(flow, kind, payload, session_hash, db_path):
    before = _hash(db_path)
    operation = flow.create(kind, payload, session_hash)["operation"]
    assert _hash(db_path) == before
    _, token = flow.approve(operation["id"], session_hash, operation["payload_hash"])
    assert _hash(db_path) == before
    executed = flow.execute(
        operation["id"], session_hash, operation["payload_hash"], token
    )
    return operation, token, executed


def test_personal_improvement_e2e_to_approved_plan_revision(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()
    _seed_days(
        cfg.data_root,
        ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-05"],
        minutes=20,
        pages=5,
    )
    agent = MainAgent(build_registry(), cfg)
    improvement_db = cfg.data_root / "improvement.db"

    analysis = agent.handle(
        "最近勉強が進まない原因を分析して", today=date(2026, 12, 7)
    )
    assert analysis.status == "ok"
    assert analysis.plan.intent == "improvement.insights"
    insights = analysis.output["outputs"]["insights"]
    assert insights["domains"]["study"]["status"] == "ok"
    assert insights["domains"]["focus"]["status"] == "ok"
    assert insights["suggestions"]
    assert not improvement_db.exists()
    analysis_text = explain_result(analysis)
    assert "Personal Insights" in analysis_text
    assert "根拠:" in analysis_text

    behavior_result = agent.handle("行動パターン", today=date(2026, 12, 7))
    assert behavior_result.plan.intent == "improvement.behavior"
    behavior = behavior_result.output["outputs"]["behavior"]
    assert behavior["time_of_day"]["best_window"] is not None
    assert behavior["interruptions"]["per_session"] == 0
    assert not improvement_db.exists()
    assert "行動分析" in explain_result(behavior_result)

    generated = generate_proposals(cfg.data_root, today="2026-12-07")
    assert len(generated["created"]) == 1
    proposal = generated["created"][0]
    proposal_id = proposal["proposal_id"]
    assert proposal["target_metric"] == "focus_minutes"
    assert proposal["expected_direction"] == "increase"

    proposal_view = explain_result(
        agent.handle("改善提案", today=date(2026, 12, 7))
    )
    assert "改善提案: 1件" in proposal_view
    assert proposal_id in proposal_view
    assert "根拠:" in proposal_view
    assert "採用・拒否は承認後に実行されます" in proposal_view

    accept = agent.propose_write("その改善案を採用して", today=date(2026, 12, 7))
    assert accept["kind"] == "improvement.proposal.accept"
    assert accept["valid"] is True
    assert accept["payload"] == {"proposal_id": proposal_id}
    assert accept["domain_db_changed"] is False

    flow = ApprovalFlow(cfg, dry_run=False, improvement_write=True)
    session_hash = _session_hash(flow)
    accept_operation, accept_token, accepted = _run_approved(
        flow, accept["kind"], accept["payload"], session_hash, improvement_db
    )
    assert accepted["status"] == "SUCCEEDED"
    assert ImprovementStore(improvement_db).get(proposal_id)["status"] == "ACCEPTED"
    with pytest.raises(ApprovalError):
        flow.execute(
            accept_operation["id"],
            session_hash,
            accept_operation["payload_hash"],
            accept_token,
        )

    start = agent.propose_write(
        "その提案の実験を開始 7日間", today=date(2026, 12, 8)
    )
    assert start["kind"] == "improvement.experiment.start"
    assert start["valid"] is True
    assert start["payload"] == {
        "proposal_id": proposal_id,
        "started_on": "2026-12-08",
        "duration_days": 7,
    }
    _, _, started = _run_approved(
        flow, start["kind"], start["payload"], session_hash, improvement_db
    )
    assert started["status"] == "SUCCEEDED"
    store = ImprovementStore(improvement_db)
    experiment = list_experiments(cfg.data_root)[0]
    experiment_id = experiment["experiment_id"]
    assert experiment["status"] == "RUNNING"
    assert experiment["started_on"] == "2026-12-08"
    assert experiment["ends_on"] == "2026-12-14"
    assert experiment["baseline"]["metrics"]["focus_minutes"] == 100
    assert store.get(proposal_id)["status"] == "ACTIVE"

    _seed_days(
        cfg.data_root,
        ["2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11", "2026-12-12"],
        minutes=30,
        pages=8,
    )
    before_running_view = _hash(improvement_db)
    running_result = agent.handle("実験結果", today=date(2026, 12, 14))
    assert running_result.plan.intent == "improvement.experiments"
    running = running_result.output["outputs"]["experiments"][0]
    assert running["experiment_id"] == experiment_id
    assert running["status"] == "RUNNING"
    running_text = explain_result(running_result)
    assert "[RUNNING]" in running_text
    assert "2026-12-08 〜 2026-12-14" in running_text
    assert _hash(improvement_db) == before_running_view

    finish = agent.propose_write(
        f"実験 {experiment_id} を終了して", today=date(2026, 12, 14)
    )
    assert finish["kind"] == "improvement.experiment.finish"
    assert finish["valid"] is True
    assert finish["payload"] == {
        "experiment_id": experiment_id,
        "ended_on": "2026-12-14",
    }
    _, _, finished = _run_approved(
        flow, finish["kind"], finish["payload"], session_hash, improvement_db
    )
    assert finished["status"] == "SUCCEEDED"
    completed = store.get_experiment(experiment_id)
    assert completed["status"] == "COMPLETED"
    result = completed["result"]
    assert result["effect"] == "consistent_with_expectation"
    assert result["comparison"]["focus_minutes"]["baseline"] == 100
    assert result["comparison"]["focus_minutes"]["current"] == 150
    assert result["comparison"]["focus_minutes"]["delta"] == 50
    assert result["causality_claimed"] is False
    assert store.get(proposal_id)["status"] == "COMPLETED"

    experiment_view = explain_result(
        agent.handle("実験結果", today=date(2026, 12, 14))
    )
    assert "consistent_with_expectation" in experiment_view
    assert "focus_minutes 100 → 150" in experiment_view
    assert "因果関係は主張しません" in experiment_view

    evaluate = agent.propose_write(
        f"実験 {experiment_id} を評価して", today=date(2026, 12, 15)
    )
    assert evaluate["kind"] == "improvement.experiment.evaluate"
    assert evaluate["valid"] is True
    _, _, evaluated = _run_approved(
        flow, evaluate["kind"], evaluate["payload"], session_hash, improvement_db
    )
    assert evaluated["status"] == "SUCCEEDED"
    assert store.get_experiment(experiment_id)["status"] == "EVALUATED"
    assert store.get(proposal_id)["status"] == "EVALUATED"

    plan = create_plan(
        StudyStore(cfg.data_root / "study.db"),
        course="OS",
        start_page=1,
        end_page=100,
        exam_on="2027-01-15",
        from_date="2026-12-15",
        daily_minutes=60,
        today="2026-12-15",
    )["plan"]
    adjustments = generate_plan_adjustments(cfg.data_root, today="2026-12-15")
    assert len(adjustments["created"]) == 1
    adjustment = adjustments["created"][0]
    adjustment_id = adjustment["adjustment_id"]
    assert adjustment["status"] == "PROPOSED"
    assert adjustment["before"]["daily_minutes"] == 60
    assert adjustment["after"]["daily_minutes"] == 66
    assert "因果関係の証明ではありません" in adjustment["reason"]
    study = StudyStore(cfg.data_root / "study.db", readonly=True)
    assert study.get_plan(plan["id"]).daily_minutes == 60
    assert study.get_plan(plan["id"]).revision == 1

    adjustments_view = explain_result(
        agent.handle("適応計画", today=date(2026, 12, 15))
    )
    assert adjustment_id in adjustments_view
    assert "60分 → 66分" in adjustments_view
    assert "適用は承認後に実行され、それまで計画は変更されません" in adjustments_view

    gui_html = render_assistant(cfg, "適応計画")
    assert "計画調整案: 1件" in gui_html
    assert adjustment_id in gui_html

    cli_buffer = StringIO()
    with redirect_stdout(cli_buffer):
        assert (
            run_improvement(
                SimpleNamespace(
                    improvement_command="plan-adjustments", status=None, json=False
                ),
                cfg,
            )
            == 0
        )
    assert adjustment_id in cli_buffer.getvalue()
    assert "60 → 66分" in cli_buffer.getvalue()

    apply = agent.propose_write(
        f"計画調整案 {adjustment_id} を適用して", today=date(2026, 12, 15)
    )
    assert apply["kind"] == "improvement.plan.apply"
    assert apply["valid"] is True
    assert apply["payload"] == {
        "adjustment_id": adjustment_id,
        "today": "2026-12-15",
    }
    study_db = cfg.data_root / "study.db"
    study_before = _hash(study_db)
    improvement_before = _hash(improvement_db)
    operation = flow.create(apply["kind"], apply["payload"], session_hash)["operation"]
    assert _hash(study_db) == study_before
    assert _hash(improvement_db) == improvement_before
    _, approval_token = flow.approve(
        operation["id"], session_hash, operation["payload_hash"]
    )
    assert _hash(study_db) == study_before
    assert _hash(improvement_db) == improvement_before
    applied = flow.execute(
        operation["id"], session_hash, operation["payload_hash"], approval_token
    )
    assert applied["status"] == "SUCCEEDED"
    assert applied["result"]["written"]["adjustment"]["status"] == "APPLIED"
    assert applied["result"]["written"]["plan"]["daily_minutes"] == 66
    assert applied["result"]["written"]["plan"]["revision"] == 2
    assert _hash(study_db) != study_before
    with pytest.raises(ApprovalError):
        flow.execute(
            operation["id"], session_hash, operation["payload_hash"], approval_token
        )


def test_ambiguous_proposal_and_rejection_do_not_guess_or_bypass_approval(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()
    store = ImprovementStore(cfg.data_root / "improvement.db")
    first, _ = store.create_proposal(
        title="提案A",
        description="A",
        target_metric="focus_minutes",
        baseline=20,
        proposed_change="Aを試す",
        expected_direction="increase",
        evidence=["根拠A"],
        source_key="ambiguous-a",
    )
    second, _ = store.create_proposal(
        title="提案B",
        description="B",
        target_metric="focus_minutes",
        baseline=20,
        proposed_change="Bを試す",
        expected_direction="increase",
        evidence=["根拠B"],
        source_key="ambiguous-b",
    )
    db_path = cfg.data_root / "improvement.db"
    before = _hash(db_path)
    agent = MainAgent(build_registry(), cfg)

    ambiguous = agent.propose_write("その改善案を採用して", today=date(2026, 12, 7))
    assert ambiguous["valid"] is False
    assert "候補が複数" in ambiguous["questions"][0]
    assert first["proposal_id"] in ambiguous["questions"][0]
    assert second["proposal_id"] in ambiguous["questions"][0]
    assert _hash(db_path) == before

    reject = agent.propose_write(
        f"改善案 {first['proposal_id']} を拒否して", today=date(2026, 12, 7)
    )
    assert reject["kind"] == "improvement.proposal.reject"
    assert reject["valid"] is True
    flow = ApprovalFlow(cfg, dry_run=False, improvement_write=True)
    session_hash = _session_hash(flow)
    _, _, rejected = _run_approved(
        flow, reject["kind"], reject["payload"], session_hash, db_path
    )
    assert rejected["status"] == "SUCCEEDED"
    assert store.get(first["proposal_id"])["status"] == "REJECTED"
    assert store.get(second["proposal_id"])["status"] == "PROPOSED"


def test_insufficient_data_is_reported_without_creating_databases(tmp_path):
    cfg = settings(tmp_path)
    agent = MainAgent(build_registry(), cfg)
    result = agent.handle(
        "最近勉強が進まない原因を分析して", today=date(2026, 12, 7)
    )
    assert result.status == "ok"
    insights = result.output["outputs"]["insights"]
    assert all(
        item["status"] != "ok" for item in insights["domains"].values()
    )
    assert insights["suggestions"][0]["key"] == "insufficient_data"
    assert "データ不足" in insights["suggestions"][0]["title"]
    assert not (cfg.data_root / "improvement.db").exists()
    assert not (cfg.data_root / "study.db").exists()
    assert not (cfg.data_root / "focus.db").exists()

    behavior = agent.handle("行動パターン", today=date(2026, 12, 7))
    assert behavior.status == "ok"
    data = behavior.output["outputs"]["behavior"]
    assert data["interruptions"]["status"] in ("insufficient", "unavailable")
    assert data["findings"] == []
    assert "推測しません" in explain_result(behavior)

    generated = generate_proposals(cfg.data_root, today="2026-12-07")
    assert generated["created"] == []
    assert generated["insufficient_data"] is True
    assert list_proposals(cfg.data_root) == []

    adjustment_empty = generate_plan_adjustments(cfg.data_root, today="2026-12-07")
    assert adjustment_empty["created"] == []
    assert adjustment_empty["skipped"]
