from __future__ import annotations

import hashlib

from core.career import CareerStore
from core.config import Settings
from core.fitness import FitnessStore
from core.gui_data import (
    career_page,
    dashboard,
    fitness_page,
    knowledge_detail,
    knowledge_page,
    planning_page,
    snapshot,
    study_page,
)
from core.knowledge import KnowledgeStore
from core.study import StudyStore


def settings(tmp_path):
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


def seed(tmp_path):
    data_root = tmp_path / "data"
    data_root.mkdir(parents=True, exist_ok=True)

    study = StudyStore(data_root / "study.db")
    study.add_session(
        studied_on="2026-12-15",
        course="operating_system",
        minutes=45,
        material="教科書",
        start_page=10,
        end_page=19,
    )
    study.add_task(course="operating_system", title="復習", due_on="2026-12-16")
    study.add_exam(
        course="operating_system",
        exam_on="2026-12-20",
        title="中間試験",
        exam_range="1-5章",
    )

    fitness = FitnessStore(data_root / "fitness.db")
    fitness.add_exercise(name="ベンチプレス", muscle_group="chest")
    fitness.log_set(
        exercise="ベンチプレス",
        performed_on="2026-12-15",
        weight_kg=60,
        reps=10,
        rpe=8,
        kind="push",
    )
    fitness.log_body(measured_on="2026-12-15", weight_kg=65.5, body_fat_pct=15.0)
    fitness.log_wellness(logged_on="2026-12-15", sleep_hours=7.5, fatigue=3)

    career = CareerStore(data_root / "career.db")
    career.add_company(name="テスト株式会社", industry="IT", location="東京")
    application = career.add_application(
        company="テスト株式会社",
        role="エンジニア",
        status="APPLIED",
        es_deadline="2026-12-18",
        occurred_on="2026-12-14",
    )
    career.add_interview(
        application=application.id,
        scheduled_at="2026-12-16T10:00:00+09:00",
        round="一次",
        format="online",
    )
    career.add_task(title="ES添削", due_on="2026-12-17")

    knowledge = KnowledgeStore(data_root / "knowledge.db")
    source = knowledge.add_source(
        title="機械学習の基礎",
        content="機械学習はデータからパターンを学ぶ。深層学習はその一部である。",
        kind="article",
        tags=["ai"],
    )
    knowledge.add_source(
        title="<script>alert(1)</script>",
        content="危険なタイトルの確認用。",
        kind="note",
        tags=["memo"],
    )
    return source


def test_snapshot_without_databases_does_not_create_files(tmp_path):
    cfg = settings(tmp_path)

    result = snapshot(cfg, today="2026-12-15")

    for name in ("study", "fitness", "career", "knowledge"):
        assert not (cfg.data_root / f"{name}.db").exists()
        assert result["dashboard"]["databases"][name]["available"] is False
        assert result[name].get("available") is False
    assert result["dashboard"]["errors"] == []


def test_pages_read_seeded_data(tmp_path):
    cfg = settings(tmp_path)
    source = seed(tmp_path)
    before = {
        name: hashlib.sha256((cfg.data_root / f"{name}.db").read_bytes()).hexdigest()
        for name in ("study", "fitness", "career", "knowledge")
    }

    data = dashboard(cfg, today="2026-12-15")
    assert data["errors"] == []
    assert data["study"]["sessions_7d"] == {"count": 1, "minutes": 45}
    assert data["study"]["tasks_open"]["count"] == 1
    assert data["study"]["exams_upcoming"]["count"] == 1
    assert data["fitness"]["exercises"]["count"] == 1
    assert data["fitness"]["sets_7d"] == {"count": 1, "reps": 10}
    assert data["fitness"]["latest_body"]["weight_kg"] == 65.5
    assert data["fitness"]["latest_wellness"]["sleep_hours"] == 7.5
    assert data["career"]["applications"] == {"total": 1, "active": 1}
    assert data["career"]["deadlines_14d"]["count"] == 1
    assert data["career"]["interviews_14d"]["count"] == 1
    assert data["career"]["tasks_open"]["count"] == 1
    assert data["knowledge"]["sources"]["count"] == 2
    assert data["knowledge"]["tags"]["count"] == 2
    kinds = {item["kind"] for item in data["upcoming"]}
    assert {"学習TODO", "試験", "ES期限", "面接", "就活TODO"} <= kinds

    study = study_page(cfg, today="2026-12-15")
    assert study["available"] is True
    assert study["sessions"][0]["minutes"] == 45
    assert study["tasks"][0]["title"] == "復習"
    assert study["exams"][0]["title"] == "中間試験"

    fitness = fitness_page(cfg, today="2026-12-15")
    assert fitness["available"] is True
    assert fitness["sets"][0]["exercise"] == "ベンチプレス"
    assert fitness["body"][0]["weight_kg"] == 65.5
    assert fitness["wellness"][0]["fatigue"] == 3

    career = career_page(cfg, today="2026-12-15")
    assert career["available"] is True
    assert career["applications"][0]["company"] == "テスト株式会社"
    assert career["interviews"][0]["scheduled_at"] == "2026-12-16T10:00+09:00"
    assert career["tasks"][0]["title"] == "ES添削"

    knowledge = knowledge_page(cfg, query="機械学習")
    assert knowledge["available"] is True
    assert [item["title"] for item in knowledge["sources"]] == ["機械学習の基礎"]
    assert knowledge["sources"][0]["tags"] == "ai"
    assert "【機械学習】" in knowledge["sources"][0]["snippet"]
    assert [item["title"] for item in knowledge_page(cfg, tag="memo")["sources"]] == [
        "<script>alert(1)</script>"
    ]

    detail = knowledge_detail(cfg, source["id"])
    assert detail is not None
    assert detail["content"].startswith("機械学習")
    assert detail["tags"] == ["ai"]
    assert knowledge_detail(cfg, "unknown") is None

    planning = planning_page(cfg, today="2026-12-15")
    assert planning["available"] is True
    assert planning["tasks_today"] == []
    assert [item["title"] for item in planning["tasks_week"]] == ["復習"]

    after = {
        name: hashlib.sha256((cfg.data_root / f"{name}.db").read_bytes()).hexdigest()
        for name in ("study", "fitness", "career", "knowledge")
    }
    assert after == before


def test_knowledge_filters_normalize_tag_and_escape_like(tmp_path):
    cfg = settings(tmp_path)
    data_root = tmp_path / "data"
    data_root.mkdir()
    knowledge = KnowledgeStore(data_root / "knowledge.db")
    knowledge.add_source(
        title="Percent",
        content="達成率は 100% です。",
        tags=["AI"],
    )
    knowledge.add_source(
        title="Underscore",
        content="snake_case の確認用。",
        tags=["memo"],
    )

    assert [item["title"] for item in knowledge_page(cfg, tag="AI")["sources"]] == ["Percent"]
    assert [item["title"] for item in knowledge_page(cfg, tag="#ＡＩ")["sources"]] == [
        "Percent"
    ]
    assert [item["title"] for item in knowledge_page(cfg, query="%")["sources"]] == [
        "Percent"
    ]
    assert [item["title"] for item in knowledge_page(cfg, query="_")["sources"]] == [
        "Underscore"
    ]
