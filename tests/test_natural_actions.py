from __future__ import annotations

import hashlib
import json
import threading
from datetime import date

import pytest

from agents.main_agent import MainAgent
from agents.natural_actions import propose_action
from core.config import Settings
from core.study import StudyStore
from ryotaos.cli import main
from services.approval_flow import ApprovalFlow
from services.gui_server import create_server
from skills.registry import build_registry


def settings(tmp_path):
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


TODAY = date(2026, 12, 15)


@pytest.fixture
def cfg(tmp_path):
    return settings(tmp_path)


def test_fitness_proposal_is_structured_and_validated():
    proposal = propose_action("ベンチ80kgを8回3セットやった", today=TODAY)
    assert proposal.kind == "fitness.log_set"
    assert proposal.valid is True
    assert proposal.payload == {
        "exercise": "ベンチプレス",
        "weight_kg": 80.0,
        "reps": 8,
        "performed_on": "2026-12-15",
        "notes": "3セット",
    }
    assert proposal.questions
    assert any("1セット分" in warning for warning in proposal.warnings)
    assert proposal.domain_db_changed is False


def test_study_proposal_extracts_course_and_pages():
    proposal = propose_action("今日は概論2のp98〜p100を勉強する", today=TODAY)
    assert proposal.kind == "study.task.add"
    assert proposal.valid is True
    assert proposal.payload["course"] == "概論2"
    assert "p98〜p100" in proposal.payload["title"]
    assert proposal.payload["due_on"] == "2026-12-15"
    assert proposal.questions


def test_career_proposal_asks_confirmation_for_ambiguous_weekday():
    proposal = propose_action("金曜日に面接がある", today=TODAY)
    assert proposal.kind == "career.task.add"
    assert proposal.valid is True
    assert proposal.payload["due_on"] == "2026-12-18"
    assert any("2026-12-18" in question for question in proposal.questions)


def test_unknown_input_and_missing_course_are_not_guessed():
    unknown = propose_action("なんかいい感じにして", today=TODAY)
    assert unknown.kind is None
    assert unknown.valid is False
    assert unknown.questions

    missing = propose_action("p10〜p12を勉強する", today=TODAY)
    assert missing.valid is False
    assert "course" in missing.missing


def test_main_agent_and_cli_expose_proposals_without_writes(cfg, capsys):
    agent = MainAgent(build_registry(), cfg)
    proposal = agent.propose_write("ベンチ80kgを8回3セットやった", today=TODAY)
    assert proposal["kind"] == "fitness.log_set"
    assert not (cfg.data_root / "fitness.db").exists()

    code = main(["agent", "propose", "金曜日に面接がある", "--json", "--today", TODAY.isoformat()], settings=cfg)
    assert code == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["kind"] == "career.task.add"
    assert not (cfg.data_root / "career.db").exists()


def test_gui_proposal_does_not_create_operations_or_change_domain_db(tmp_path):
    cfg = settings(tmp_path)
    (cfg.data_root).mkdir()
    StudyStore(cfg.data_root / "study.db").add_session(
        studied_on="2026-12-15", course="os", minutes=45
    )
    before = hashlib.sha256((cfg.data_root / "study.db").read_bytes()).hexdigest()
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
            {"text": "今日は概論2のp98〜p100を勉強する", "csrf_token": csrf},
        )
        assert status == 200
        proposal = json.loads(raw)
        assert proposal["kind"] == "study.task.add"
        assert proposal["valid"] is True
        assert flow.store.list_all() == []
        assert hashlib.sha256((cfg.data_root / "study.db").read_bytes()).hexdigest() == before

        status, _, _ = client.request(
            "POST",
            "/write/preview",
            {
                "kind": proposal["kind"],
                "payload_json": json.dumps(proposal["payload"], ensure_ascii=False),
                "requires_confirm": "1",
                "csrf_token": csrf,
            },
        )
        assert status == 400
        assert flow.store.list_all() == []
    finally:
        gui.shutdown()
        gui.server_close()
        thread.join(timeout=5)
