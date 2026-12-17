from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import pytest

from core.config import Settings
from core.fitness import FitnessStore
from core.focus import FocusStore
from core.gui_write import hash_token
from core.improvement_loop import ImprovementError, ImprovementStore, list_experiments
from core.study import StudyStore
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


def _seed_days(root, days, *, minutes, pages, rating=3, interruption=1):
    focus = FocusStore(root / "focus.db")
    study = StudyStore(root / "study.db")
    fitness = FitnessStore(root / "fitness.db")
    for day in days:
        started = f"{day}T09:00:00+09:00"
        session = focus.start_session(
            "学習", 45, started_on=day, started_at=started
        )
        for _ in range(interruption):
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
        focus.reflect_session("振り返り", rating=rating, session_id=session.id)
        study.add_session(
            studied_on=day,
            course="OS",
            minutes=minutes,
            start_page=1,
            end_page=1 + pages,
        )
        fitness.log_wellness(logged_on=day, sleep_hours=7, fatigue=4)


def _accepted_proposal(root, *, metric="focus_minutes", direction="increase"):
    store = ImprovementStore(root / "improvement.db")
    proposal, _ = store.create_proposal(
        title="集中時間を伸ばす",
        description="45分の集中を試す",
        target_metric=metric,
        baseline=30,
        proposed_change="45分集中して10分休憩する",
        expected_direction=direction,
        evidence=["計測済みの集中時間"],
        confidence="low",
        source_key=f"test-{metric}-{direction}",
    )
    store.accept(proposal["proposal_id"], note="試す")
    return proposal["proposal_id"]


def test_experiment_saves_baseline_compares_and_evaluates(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()
    _seed_days(
        cfg.data_root,
        ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"],
        minutes=30,
        pages=5,
    )
    _seed_days(
        cfg.data_root,
        ["2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"],
        minutes=45,
        pages=8,
    )
    proposal_id = _accepted_proposal(cfg.data_root)
    store = ImprovementStore(cfg.data_root / "improvement.db")
    experiment = store.start_experiment(
        proposal_id,
        duration_days=7,
        started_on="2026-12-08",
        variant_a="30分集中",
        variant_b="45分集中",
        confounders_note="試験前週",
    )
    assert experiment["status"] == "RUNNING"
    assert experiment["ends_on"] == "2026-12-14"
    assert experiment["baseline"]["metrics"]["focus_minutes"] == 120
    assert experiment["baseline"]["sample"]["focus_sessions"] == 4
    assert experiment["baseline"]["confounders"]["courses"] == ["OS"]
    assert store.get(proposal_id)["status"] == "ACTIVE"

    with pytest.raises(ImprovementError):
        store.start_experiment(proposal_id, duration_days=7, started_on="2026-12-08")
    with pytest.raises(ImprovementError):
        store.finish_experiment(experiment["experiment_id"], ended_on="2026-12-13")

    finished = store.finish_experiment(
        experiment["experiment_id"],
        ended_on="2026-12-14",
        confounders_note="睡眠は安定",
    )
    assert finished["status"] == "COMPLETED"
    result = finished["result"]
    assert result["effect"] == "consistent_with_expectation"
    assert result["effect_unknown"] is False
    assert result["causality_claimed"] is False
    assert result["comparison"]["focus_minutes"]["baseline"] == 120
    assert result["comparison"]["focus_minutes"]["current"] == 180
    assert result["comparison"]["focus_minutes"]["delta"] == 60
    assert result["confounders"]["user_note"] == "睡眠は安定"
    assert result["confounders"]["start_note"] == "試験前週"
    assert result["limitations"]
    assert store.get(proposal_id)["status"] == "COMPLETED"

    evaluated = store.evaluate_experiment(experiment["experiment_id"])
    assert evaluated["status"] == "EVALUATED"
    assert store.get(proposal_id)["status"] == "EVALUATED"
    assert list_experiments(cfg.data_root)[0]["experiment_id"] == experiment["experiment_id"]


def test_experiment_requires_accepted_proposal_and_short_period_is_unknown(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()
    proposal_id = _accepted_proposal(cfg.data_root)
    store = ImprovementStore(cfg.data_root / "improvement.db")
    experiment = store.start_experiment(
        proposal_id, duration_days=7, started_on="2026-11-08"
    )
    finished = store.finish_experiment(
        experiment["experiment_id"], ended_on="2026-11-14"
    )
    assert finished["result"]["effect"] == "unknown"
    assert finished["result"]["effect_unknown"] is True
    assert "不足" in finished["result"]["reason"]

    proposed, _ = store.create_proposal(
        title="未採用",
        description="",
        target_metric="focus_minutes",
        baseline=None,
        proposed_change="試す",
        expected_direction="increase",
        evidence=["根拠"],
        source_key="not-accepted",
    )
    with pytest.raises(ImprovementError):
        store.start_experiment(proposed["proposal_id"], duration_days=7)


def test_experiment_operations_require_approval_and_prevent_replay(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()
    _seed_days(
        cfg.data_root,
        ["2026-11-24", "2026-11-25", "2026-11-26", "2026-12-01"],
        minutes=30,
        pages=5,
    )
    proposal_id = _accepted_proposal(cfg.data_root)
    flow = ApprovalFlow(cfg, dry_run=False, improvement_write=True)
    session_id, _ = flow.store.create_session()
    session_hash = hash_token(session_id)

    detail = flow.create(
        "improvement.experiment.start",
        {
            "proposal_id": proposal_id,
            "duration_days": 1,
            "started_on": "2026-12-01",
            "confounders_note": "テスト",
        },
        session_hash,
    )
    operation = detail["operation"]
    _, token = flow.approve(operation["id"], session_hash, operation["payload_hash"])
    started = flow.execute(
        operation["id"], session_hash, operation["payload_hash"], token
    )
    assert started["status"] == "SUCCEEDED"
    experiment_id = started["result"]["written"]["experiment"]["experiment_id"]
    store = ImprovementStore(cfg.data_root / "improvement.db")
    assert store.get(proposal_id)["status"] == "ACTIVE"

    with pytest.raises(ApprovalError):
        flow.execute(operation["id"], session_hash, operation["payload_hash"], token)

    def run(kind, payload):
        item = flow.create(kind, payload, session_hash)["operation"]
        _, approval = flow.approve(item["id"], session_hash, item["payload_hash"])
        return flow.execute(item["id"], session_hash, item["payload_hash"], approval)

    finished = run(
        "improvement.experiment.finish",
        {"experiment_id": experiment_id, "ended_on": "2026-12-01"},
    )
    assert finished["status"] == "SUCCEEDED"
    evaluated = run(
        "improvement.experiment.evaluate", {"experiment_id": experiment_id}
    )
    assert evaluated["status"] == "SUCCEEDED"
    assert store.get_experiment(experiment_id)["status"] == "EVALUATED"


def test_experiment_dry_run_is_unchanged_and_cli_is_read_only(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()
    _seed_days(
        cfg.data_root,
        ["2026-11-24", "2026-11-25", "2026-11-26", "2026-12-01"],
        minutes=30,
        pages=5,
    )
    proposal_id = _accepted_proposal(cfg.data_root)
    db = cfg.data_root / "improvement.db"
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    flow = ApprovalFlow(cfg)
    session_id, _ = flow.store.create_session()
    session_hash = hash_token(session_id)
    operation = flow.create(
        "improvement.experiment.start",
        {"proposal_id": proposal_id, "duration_days": 1, "started_on": "2026-12-01"},
        session_hash,
    )["operation"]
    _, token = flow.approve(operation["id"], session_hash, operation["payload_hash"])
    result = flow.execute(operation["id"], session_hash, operation["payload_hash"], token)
    assert result["status"] == "SUCCEEDED"
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before

    store = ImprovementStore(db)
    experiment = store.start_experiment(
        proposal_id, duration_days=1, started_on="2026-12-01"
    )
    args = SimpleNamespace(
        improvement_command="experiment-show",
        experiment_id=experiment["experiment_id"],
        json=True,
    )
    import io
    from contextlib import redirect_stdout

    buffer = io.StringIO()
    with redirect_stdout(buffer):
        assert run_improvement(args, cfg) == 0
    payload = json.loads(buffer.getvalue())
    assert payload["experiment_id"] == experiment["experiment_id"]
    assert payload["status"] == "RUNNING"
