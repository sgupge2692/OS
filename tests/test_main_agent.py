import json
from datetime import date

from agents.main_agent import EXAMPLES, RULES, MainAgent
from core.career import CareerStore
from core.config import Settings
from core.fitness import FitnessStore
from core.study import StudyStore
from ryotaos.cli import main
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


def agent(cfg):
    return MainAgent(build_registry(), cfg)


def test_rules_reference_registered_skills():
    registry = build_registry()
    for rule in RULES:
        assert rule.skill in registry


def test_route_read_only_intents(tmp_path):
    cfg = settings(tmp_path)
    a = agent(cfg)

    plan = a.route("今日のまとめ", today=TODAY)
    assert plan.intent == "daily.summary"
    assert plan.skill == "daily.summary"
    assert plan.read_only is True
    assert plan.payload == {"action": "summary", "today": "2026-12-15"}

    plan = a.route("今日のTODO", today=TODAY)
    assert plan.intent == "planning.today"
    assert plan.skill == "university.planning"
    assert plan.read_only is True
    assert plan.payload == {"action": "today", "today": "2026-12-15"}

    plan = a.route("今週の予定", today=TODAY)
    assert plan.intent == "planning.week"
    assert plan.payload["action"] == "week"
    assert plan.payload["days"] == 7

    plan = a.route("学習の振り返り", today=TODAY)
    assert plan.intent == "study.analytics"
    assert plan.skill == "university.analytics"
    assert plan.payload["days"] == 7

    plan = a.route("学習状況", today=TODAY)
    assert plan.intent == "study.status"

    plan = a.route("筋トレ状況", today=TODAY)
    assert plan.intent == "fitness.status"

    plan = a.route("フィットネス分析 14日", today=TODAY)
    assert plan.intent == "fitness.analytics"
    assert plan.skill == "health.fitness"
    assert plan.read_only is True
    assert plan.payload == {"action": "analytics", "days": 14, "today": "2026-12-15"}

    plan = a.route("フィットネス分析", today=TODAY)
    assert plan.payload["days"] == 28

    plan = a.route("ベンチプレスの目安", today=TODAY)
    assert plan.intent == "fitness.suggest"
    assert plan.payload == {"action": "suggest", "exercise": "ベンチプレス"}

    plan = a.route("就活の期限", today=TODAY)
    assert plan.intent == "career.deadlines"
    assert plan.payload == {"action": "deadlines", "days": 14, "today": "2026-12-15"}

    plan = a.route("就活の状況 直近14日", today=TODAY)
    assert plan.intent == "career.summary"
    assert plan.payload["days"] == 14

    plan = a.route("面接予定", today=TODAY)
    assert plan.intent == "career.interview_list"
    assert plan.payload["upcoming"] is True

    plan = a.route("企業一覧", today=TODAY)
    assert plan.intent == "career.company_list"


def test_route_write_intents_and_slots(tmp_path):
    cfg = settings(tmp_path)
    a = agent(cfg)

    plan = a.route("「数学」を45分勉強した 12/14 p10-p20", today=TODAY)
    assert plan.intent == "study.log"
    assert plan.read_only is False
    assert plan.payload["course"] == "数学"
    assert plan.payload["minutes"] == 45
    assert plan.payload["studied_on"] == "2026-12-14"
    assert (plan.payload["start_page"], plan.payload["end_page"]) == (10, 20)

    plan = a.route("「ベンチプレス」を60kgで8回記録 RPE 8", today=TODAY)
    assert plan.intent == "fitness.log"
    assert plan.read_only is False
    assert plan.payload["exercise"] == "ベンチプレス"
    assert plan.payload["weight_kg"] == 60.0
    assert plan.payload["reps"] == 8
    assert plan.payload["rpe"] == 8.0

    plan = a.route("就活TODOを「ESを添削する」で追加 2026-12-18", today=TODAY)
    assert plan.intent == "career.task_add"
    assert plan.read_only is False
    assert plan.payload["title"] == "ESを添削する"
    assert plan.payload["due_on"] == "2026-12-18"

    plan = a.route("タスクを「レポートを書く」で追加", today=TODAY)
    assert plan.intent == "planning.add_task"
    assert plan.missing == ["course"]

    plan = a.route("勉強した", today=TODAY)
    assert plan.intent == "study.log"
    assert plan.missing == ["course", "minutes"]


def test_handle_executes_read_only_and_confirms_writes(tmp_path):
    cfg = settings(tmp_path)
    a = agent(cfg)

    result = a.handle("今日のまとめ", today=TODAY)
    assert result.status == "ok"
    assert result.output["outputs"]["summary"]["date"] == "2026-12-15"

    result = a.handle("今日のTODO", today=TODAY)
    assert result.status == "ok"
    assert result.output["status"] == "ok"

    result = a.handle("「数学」を45分勉強した", today=TODAY)
    assert result.status == "needs_confirmation"
    assert result.output is None

    result = a.handle("「数学」を45分勉強した", today=TODAY, execute=True)
    assert result.status == "ok"
    sessions = StudyStore(cfg.data_root / "study.db").list_sessions()
    assert len(sessions) == 1
    assert sessions[0].course == "数学"
    assert sessions[0].minutes == 45

    result = a.handle("「数学」を45分勉強した", today=TODAY, overrides={"minutes": 30}, execute=True)
    assert result.status == "ok"
    sessions = StudyStore(cfg.data_root / "study.db").list_sessions()
    assert sessions[0].minutes == 30

    result = a.handle("勉強した", today=TODAY, execute=True)
    assert result.status == "needs_input"
    assert len(result.plan.questions) == 2

    result = a.handle("こんにちは", today=TODAY)
    assert result.status == "unknown"
    assert result.plan.intent is None


def test_route_fitness_and_career_execution(tmp_path):
    cfg = settings(tmp_path)
    FitnessStore(cfg.data_root / "fitness.db").add_exercise(name="ベンチプレス", muscle_group="chest")
    career = CareerStore(cfg.data_root / "career.db")
    career.add_company(name="テスト株式会社")
    career.add_application(
        company="テスト株式会社",
        role="エンジニア",
        status="APPLIED",
        applied_on="2026-12-14",
        es_deadline="2026-12-20",
    )

    a = agent(cfg)
    result = a.handle("「ベンチプレス」を60kgで8回記録", today=TODAY, execute=True)
    assert result.status == "ok"
    sets = FitnessStore(cfg.data_root / "fitness.db").list_sets(exercise="ベンチプレス")
    assert len(sets) == 1
    assert sets[0].weight_kg == 60.0
    assert sets[0].reps == 8

    result = a.handle("ベンチプレスの目安", today=TODAY)
    assert result.status == "ok"
    assert result.output["outputs"]["suggestion"]["weight_kg"] == 62.5

    result = a.handle("フィットネス分析 7日", today=TODAY)
    assert result.status == "ok"
    analytics = result.output["outputs"]
    assert analytics["available"] is True
    assert analytics["totals"]["sessions"] == 1
    assert analytics["by_exercise"][0]["exercise"] == "ベンチプレス"
    from agents.explain import explain_result

    explained = explain_result(result)
    assert "セッション: 1" in explained
    assert "ベンチプレス" in explained

    result = a.handle("就活の期限", today=TODAY)
    assert result.status == "ok"
    deadlines = result.output["outputs"]["deadlines"]
    assert len(deadlines) == 1
    assert deadlines[0]["kind"] == "es_deadline"

    result = a.handle("就活の状況", today=TODAY)
    assert result.status == "ok"
    assert result.output["outputs"]["applications"]["total"] == 1

    result = a.handle(
        "就活TODOを「ESを添削する」で追加",
        today=TODAY,
        execute=True,
    )
    assert result.status == "ok"
    tasks = career.list_tasks()
    assert len(tasks) == 1
    assert tasks[0].title == "ESを添削する"


def test_agent_cli(tmp_path, capsys):
    cfg = settings(tmp_path)

    assert main(["agent", "intents", "--json"], settings=cfg) == 0
    intents = json.loads(capsys.readouterr().out)
    assert any(item["intent"] == "career.summary" for item in intents)
    assert any(item["intent"] == "study.log" and item["read_only"] is False for item in intents)

    assert main(["agent", "route", "「数学」を45分勉強した", "--today", "2026-12-15"], settings=cfg) == 0
    out = capsys.readouterr().out
    assert "study.log" in out
    assert "書き込み" in out

    assert (
        main(
            [
                "agent",
                "ask",
                "「数学」を45分勉強した",
                "--today",
                "2026-12-15",
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "needs_confirmation"

    assert (
        main(
            [
                "agent",
                "ask",
                "「数学」を45分勉強した",
                "--today",
                "2026-12-15",
                "--execute",
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "ok"
    assert payload["output"]["outputs"]["minutes"] == 45

    assert (
        main(
            ["agent", "ask", "今日のTODO", "--today", "2026-12-15", "--json"],
            settings=cfg,
        )
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "ok"
    assert payload["plan"]["intent"] == "planning.today"

    assert main(["agent", "route", "こんにちは", "--json"], settings=cfg) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["intent"] is None

    assert (
        main(
            [
                "agent",
                "ask",
                "学習状況",
                "--today",
                "2026-12-15",
                "--course",
                "数学",
            ],
            settings=cfg,
        )
        == 0
    )
    assert "数学" in capsys.readouterr().out


def test_examples_are_all_routable(tmp_path):
    cfg = settings(tmp_path)
    a = agent(cfg)
    for example in EXAMPLES:
        plan = a.route(example, today=TODAY)
        assert plan.intent is not None, example
        assert plan.skill is not None


def test_route_and_execute_knowledge(tmp_path):
    cfg = settings(tmp_path)
    from core.knowledge import KnowledgeStore

    store = KnowledgeStore(cfg.data_root / "knowledge.db")
    store.add_source(
        title="機械学習の基礎",
        content="機械学習はデータからパターンを学ぶ。深層学習はその一部である。",
        tags=["ai"],
    )

    a = agent(cfg)
    plan = a.route("知識を検索「機械学習」", today=TODAY)
    assert plan.intent == "knowledge.search"
    assert plan.skill == "knowledge.base"
    assert plan.read_only is True
    assert plan.payload == {"action": "search", "query": "機械学習"}

    plan = a.route("知識を検索", today=TODAY)
    assert plan.intent == "knowledge.search"
    assert plan.missing == ["query"]
    result = a.handle("知識を検索", today=TODAY)
    assert result.status == "needs_input"

    assert a.route("ナレッジ一覧", today=TODAY).intent == "knowledge.list"
    assert a.route("ナレッジの統計", today=TODAY).intent == "knowledge.stats"

    result = a.handle("知識を検索「機械学習」", today=TODAY)
    assert result.status == "ok"
    results = result.output["outputs"]["results"]
    assert len(results) == 1
    assert results[0]["title"] == "機械学習の基礎"

    plan = a.route("知識に質問「深層学習とは」", today=TODAY)
    assert plan.intent == "knowledge.ask"
    assert plan.skill == "knowledge.base"
    assert plan.read_only is True
    assert plan.payload == {"action": "ask", "query": "深層学習とは"}
    result = a.handle("知識に質問「深層学習とは」", today=TODAY)
    assert result.status == "ok"
    answer = result.output["outputs"]
    assert answer["found"] is True
    assert "深層学習" in answer["answer"]
    assert answer["citations"][0]["title"] == "機械学習の基礎"
    from agents.explain import explain_result

    explained = explain_result(result)
    assert "出典: 機械学習の基礎" in explained

    result = a.handle("ナレッジ一覧", today=TODAY)
    assert result.status == "ok"
    assert len(result.output["outputs"]["sources"]) == 1

    result = a.handle("ナレッジの統計", today=TODAY)
    assert result.status == "ok"
    assert result.output["outputs"]["stats"]["total"] == 1


def test_agent_cli_improvement_ask_is_human_readable(tmp_path, capsys):
    cfg = settings(tmp_path)

    assert (
        main(
            [
                "agent",
                "ask",
                "最近勉強が進まない原因を分析して",
                "--today",
                "2026-12-15",
            ],
            settings=cfg,
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "Personal Insights" in out
    assert "データ不足" in out
    assert '"domains"' not in out
    assert not (cfg.data_root / "improvement.db").exists()

    assert (
        main(
            ["agent", "ask", "行動パターン", "--today", "2026-12-15"],
            settings=cfg,
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "行動分析" in out
    assert "推測しません" in out
    assert '"findings"' not in out
    assert not (cfg.data_root / "focus.db").exists()
