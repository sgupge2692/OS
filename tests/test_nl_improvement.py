from __future__ import annotations

import hashlib
import json
import threading
from datetime import date

import pytest

from agents.main_agent import MainAgent
from agents.natural_actions import propose_action
from core.adaptive_planning import AdaptivePlanStore
from core.config import Settings
from core.gui_write import hash_token
from core.improvement_loop import ImprovementStore
from core.skill import SkillContext
from ryotaos.cli import main
from services.approval_flow import ApprovalError, ApprovalFlow
from services.gui_server import create_server
from skills.registry import build_registry

TODAY = date(2026, 12, 15)


def settings(tmp_path):
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


def _proposal(root, *, title="集中時間を伸ばす", source_key="nl-test"):
    store = ImprovementStore(root / "improvement.db")
    proposal, _ = store.create_proposal(
        title=title,
        description="45分の集中を試す",
        target_metric="focus_minutes",
        baseline=30,
        proposed_change="45分集中して10分休憩する",
        expected_direction="increase",
        evidence=["計測済みの集中時間"],
        confidence="low",
        source_key=source_key,
    )
    return proposal["proposal_id"]


def _hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_improvement_skill_is_readonly_and_handles_missing_db(tmp_path):
    cfg = settings(tmp_path)
    registry = build_registry()
    context = SkillContext(settings=cfg)

    insights = registry.run(
        "personal.improvement",
        {"action": "insights", "days": 7, "today": TODAY.isoformat()},
        context,
    )
    assert insights.status == "ok"
    assert insights.outputs["insights"]["period"]["days"] == 7
    assert not (cfg.data_root / "study.db").exists()
    assert not (cfg.data_root / "focus.db").exists()
    assert not (cfg.data_root / "improvement.db").exists()

    behavior = registry.run(
        "personal.improvement",
        {"action": "behavior", "days": 14, "today": TODAY.isoformat()},
        context,
    )
    assert behavior.status == "ok"
    assert behavior.outputs["behavior"]["period"]["days"] == 14
    assert not (cfg.data_root / "improvement.db").exists()

    for action, key in (
        ("proposals", "proposals"),
        ("experiments", "experiments"),
        ("plan_adjustments", "plan_adjustments"),
    ):
        result = registry.run("personal.improvement", {"action": action}, context)
        assert result.status == "ok"
        assert result.outputs[key] == []
    assert not (cfg.data_root / "improvement.db").exists()

    missing = registry.run("personal.improvement", {"action": "experiment"}, context)
    assert missing.status == "error"
    assert "experiment_id" in missing.errors[0]


def test_improvement_skill_reads_saved_records_without_changes(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()
    proposal_id = _proposal(cfg.data_root)
    store = ImprovementStore(cfg.data_root / "improvement.db")
    store.accept(proposal_id)
    experiment = store.start_experiment(
        proposal_id, duration_days=1, started_on="2026-12-14"
    )
    db_path = cfg.data_root / "improvement.db"
    before = _hash(db_path)
    registry = build_registry()
    context = SkillContext(settings=cfg)

    proposals = registry.run(
        "personal.improvement", {"action": "proposals", "status": "ACTIVE"}, context
    )
    assert proposals.outputs["proposals"][0]["proposal_id"] == proposal_id

    experiments = registry.run(
        "personal.improvement", {"action": "experiments"}, context
    )
    assert experiments.outputs["experiments"][0]["experiment_id"] == experiment["experiment_id"]

    detail = registry.run(
        "personal.improvement",
        {"action": "experiment", "experiment_id": experiment["experiment_id"]},
        context,
    )
    assert detail.outputs["experiment"]["status"] == "RUNNING"
    assert _hash(db_path) == before


def test_routes_improvement_intents(tmp_path):
    cfg = settings(tmp_path)
    agent = MainAgent(build_registry(), cfg)

    plan = agent.route("今週の勉強どう？", today=TODAY)
    assert plan.intent == "improvement.insights"
    assert plan.skill == "personal.improvement"
    assert plan.read_only is True
    assert plan.payload == {
        "action": "insights",
        "days": 7,
        "today": "2026-12-15",
    }

    behavior = agent.route("行動パターン", today=TODAY)
    assert behavior.intent == "improvement.behavior"
    assert behavior.payload["action"] == "behavior"
    assert behavior.payload["days"] == 14

    compare = agent.route("先週と比較", today=TODAY)
    assert compare.intent == "improvement.compare"
    assert compare.payload["action"] == "behavior"
    assert compare.payload["days"] == 14

    proposals = agent.route("改善提案", today=TODAY)
    assert proposals.intent == "improvement.proposals"
    assert proposals.payload == {"action": "proposals"}

    experiments = agent.route("実験結果", today=TODAY)
    assert experiments.intent == "improvement.experiments"
    assert experiments.payload == {"action": "experiments"}

    detail = agent.route("実験 exp-abc123 の詳細", today=TODAY)
    assert detail.intent == "improvement.experiment"
    assert detail.payload == {"action": "experiment", "experiment_id": "exp-abc123"}

    adjustments = agent.route("適応計画", today=TODAY)
    assert adjustments.intent == "improvement.plan_adjustments"
    assert adjustments.payload == {"action": "plan_adjustments"}

    result = agent.handle("改善提案", today=TODAY)
    assert result.status == "ok"
    assert result.output["outputs"]["proposals"] == []
    assert not (cfg.data_root / "improvement.db").exists()


def test_natural_proposal_accept_goes_through_approval_flow(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()
    proposal_id = _proposal(cfg.data_root)
    db_path = cfg.data_root / "improvement.db"
    before = _hash(db_path)
    agent = MainAgent(build_registry(), cfg)

    proposal = agent.propose_write(f"改善提案 {proposal_id} を採用して", today=TODAY)
    assert proposal["kind"] == "improvement.proposal.accept"
    assert proposal["valid"] is True
    assert proposal["payload"] == {"proposal_id": proposal_id}
    assert proposal["domain_db_changed"] is False
    assert proposal["questions"]
    assert _hash(db_path) == before

    flow = ApprovalFlow(cfg, dry_run=False, improvement_write=True)
    session_id, _ = flow.store.create_session()
    session_hash = hash_token(session_id)
    detail = flow.create(proposal["kind"], proposal["payload"], session_hash)
    operation = detail["operation"]
    _, token = flow.approve(operation["id"], session_hash, operation["payload_hash"])
    executed = flow.execute(operation["id"], session_hash, operation["payload_hash"], token)
    assert executed["status"] == "SUCCEEDED"
    assert ImprovementStore(db_path, readonly=True).get(proposal_id)["status"] == "ACCEPTED"
    with pytest.raises(ApprovalError):
        flow.execute(operation["id"], session_hash, operation["payload_hash"], token)


def test_natural_ambiguous_targets_are_not_guessed(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()
    first = _proposal(cfg.data_root, title="提案A", source_key="a")
    second = _proposal(cfg.data_root, title="提案B", source_key="b")
    agent = MainAgent(build_registry(), cfg)
    db_path = cfg.data_root / "improvement.db"
    before = _hash(db_path)

    ambiguous = agent.propose_write("提案を採用して", today=TODAY)
    assert ambiguous["valid"] is False
    assert "候補が複数" in ambiguous["questions"][0]
    assert first in ambiguous["questions"][0]
    assert second in ambiguous["questions"][0]

    missing = propose_action("提案を採用して", today=TODAY)
    assert missing.valid is False
    assert missing.questions

    explicit_reject = agent.propose_write(
        f"改善提案 {first} を拒否して", today=TODAY
    )
    assert explicit_reject["valid"] is True
    assert explicit_reject["kind"] == "improvement.proposal.reject"
    assert explicit_reject["payload"] == {"proposal_id": first}
    assert _hash(db_path) == before

    store = ImprovementStore(db_path)
    store.reject(first)
    after_reject = _hash(db_path)
    wrong_state = agent.propose_write(f"提案 {first} を採用して", today=TODAY)
    assert wrong_state["valid"] is False
    assert "REJECTED" in wrong_state["questions"][0]

    unknown = agent.propose_write("提案 imp-missing を採用して", today=TODAY)
    assert unknown["valid"] is False
    assert "見つかりません" in unknown["questions"][0]
    assert _hash(db_path) == after_reject


def test_natural_experiment_and_plan_operations_require_target_state(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()
    proposal_id = _proposal(cfg.data_root, source_key="exp-test")
    store = ImprovementStore(cfg.data_root / "improvement.db")
    agent = MainAgent(build_registry(), cfg)

    wrong_start = agent.propose_write(f"提案 {proposal_id} の実験を開始して", today=TODAY)
    assert wrong_start["valid"] is False
    assert "ACCEPTED" in wrong_start["questions"][0]

    store.accept(proposal_id)
    start = agent.propose_write(
        f"提案 {proposal_id} の実験を開始 7日間", today=TODAY
    )
    assert start["valid"] is True
    assert start["kind"] == "improvement.experiment.start"
    assert start["payload"] == {
        "proposal_id": proposal_id,
        "started_on": "2026-12-15",
        "duration_days": 7,
    }

    experiment = store.start_experiment(
        proposal_id, duration_days=1, started_on="2026-12-01"
    )
    experiment_id = experiment["experiment_id"]
    finish = agent.propose_write(f"実験 {experiment_id} を終了して", today=TODAY)
    assert finish["valid"] is True
    assert finish["kind"] == "improvement.experiment.finish"
    assert finish["payload"] == {
        "experiment_id": experiment_id,
        "ended_on": "2026-12-15",
    }

    wrong_evaluate = agent.propose_write(
        f"実験 {experiment_id} を評価して", today=TODAY
    )
    assert wrong_evaluate["valid"] is False
    assert "COMPLETED" in wrong_evaluate["questions"][0]

    store.finish_experiment(experiment_id, ended_on="2026-12-01")
    evaluate = agent.propose_write(f"実験 {experiment_id} を評価して", today=TODAY)
    assert evaluate["valid"] is True
    assert evaluate["payload"] == {"experiment_id": experiment_id}

    adjustments = AdaptivePlanStore(cfg.data_root / "improvement.db")
    adjustment = adjustments.create(
        experiment_id=experiment_id,
        proposal_id=proposal_id,
        plan_id="plan-1",
        adjustment_type="daily_minutes",
        before={"daily_minutes": 60},
        after={"daily_minutes": 66, "step_minutes": 6},
        reason="テスト用の小幅な調整案",
    )
    adjustment_id = adjustment["adjustment_id"]
    apply = agent.propose_write(
        f"計画調整案 {adjustment_id} を適用して", today=TODAY
    )
    assert apply["valid"] is True
    assert apply["payload"] == {
        "adjustment_id": adjustment_id,
        "today": "2026-12-15",
    }
    reject = agent.propose_write(
        f"計画調整案 {adjustment_id} を拒否して", today=TODAY
    )
    assert reject["valid"] is True
    assert reject["kind"] == "improvement.plan.reject"
    assert reject["payload"] == {"adjustment_id": adjustment_id}

    second = adjustments.create(
        experiment_id=experiment_id,
        proposal_id=proposal_id,
        plan_id="plan-2",
        adjustment_type="daily_minutes",
        before={"daily_minutes": 60},
        after={"daily_minutes": 66, "step_minutes": 6},
        reason="2件目",
    )
    assert second["status"] == "PROPOSED"
    ambiguous = agent.propose_write("計画調整案を適用して", today=TODAY)
    assert ambiguous["valid"] is False
    assert "候補が複数" in ambiguous["questions"][0]


def test_gui_natural_proposal_and_cli_do_not_change_db(tmp_path, capsys):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()
    proposal_id = _proposal(cfg.data_root)
    db_path = cfg.data_root / "improvement.db"
    before = _hash(db_path)

    code = main(
        [
            "agent",
            "propose",
            f"改善提案 {proposal_id} を採用して",
            "--json",
            "--today",
            TODAY.isoformat(),
        ],
        settings=cfg,
    )
    assert code == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["kind"] == "improvement.proposal.accept"
    assert printed["valid"] is True
    assert _hash(db_path) == before

    flow = ApprovalFlow(cfg)
    gui = create_server(cfg, "127.0.0.1", 0, approval_flow=flow)
    thread = threading.Thread(target=gui.serve_forever, daemon=True)
    thread.start()
    try:
        from test_approval_workflow import Client

        client = Client(gui)
        csrf = client.login(flow.auth_token_path.read_text().strip())
        status, _, raw = client.request(
            "POST",
            "/write/agent/propose",
            {
                "text": f"改善提案 {proposal_id} を採用して",
                "csrf_token": csrf,
            },
        )
        assert status == 200
        proposal = json.loads(raw)
        assert proposal["kind"] == "improvement.proposal.accept"
        assert proposal["valid"] is True
        assert flow.store.list_all() == []
        assert _hash(db_path) == before
    finally:
        gui.shutdown()
        gui.server_close()
        thread.join(timeout=5)


def test_pure_proposal_action_without_db_supports_explicit_ids():
    proposal = propose_action("改善提案 imp-abc123 を採用して", today=TODAY)
    assert proposal.kind == "improvement.proposal.accept"
    assert proposal.valid is True
    assert proposal.payload == {"proposal_id": "imp-abc123"}

    missing = propose_action("提案を採用して", today=TODAY)
    assert missing.valid is False
    assert missing.questions
