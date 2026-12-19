from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from agents.agent_company import build_design_review
from core.agent_roles import ROLE_KEYS, ROLES
from core.config import Settings
from services.autonomous_development import _summary as autonomous_summary
from services.team_selection import (
    REQUIRED_ROLES,
    TeamSelectionError,
    detect_task_type,
    select_team,
    selected_role_keys,
)


def _settings(tmp_path):
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


def test_low_risk_simple_bug_fix_selects_minimum_mandatory_team():
    selection = select_team("Pythonのバグを修正する")
    assert selection["task_type"] == "bug_fix"
    assert selection["difficulty"]["level"] == "low"
    assert selection["risk"]["level"] == "low"
    assert selection["selected_role_keys"] == list(REQUIRED_ROLES)
    assert selection["selected_role_keys"] == ["software_engineer", "qa_engineer"]
    assert selection["team_size"] == 2
    assert selection["risk"]["requires_user_approval"] is False
    assert selection["safety"]["safety_rules_relaxed"] is False
    assert selection["safety"]["can_override_safety"] is False
    assert selection["verification"]["independent_verification"] is False
    assert {item["key"] for item in selection["excluded_roles"]} == {
        "ceo",
        "cto",
        "product_manager",
        "security_engineer",
        "ui_ux_designer",
        "devops_engineer",
    }
    assert all(item["reason"] for item in selection["excluded_roles"])
    assert all(role["reasons"] for role in selection["selected_roles"])


def test_task_type_and_risk_follow_task_signals():
    assert detect_task_type("認証と権限のセキュリティ監査を行う") == "security"
    assert detect_task_type("Docker ComposeとCIを更新する") == "devops"
    assert detect_task_type("React + FastAPI + SQLiteで筋トレ管理Webアプリを作って") == "webapp"
    assert detect_task_type("FastAPIのエンドポイントを追加する") == "api"
    assert detect_task_type("SQLiteのCRUDを実装する") == "database"
    assert detect_task_type("Reactコンポーネントを作る") == "frontend"
    assert detect_task_type("pytestの失敗を直す") == "test"
    assert detect_task_type("関数をリファクタリングする") == "refactor"
    assert detect_task_type("READMEを書く") == "docs"
    assert detect_task_type("Pythonのバグを修正する") == "bug_fix"
    assert detect_task_type("挨拶を返す") == "general"


def test_requested_role_examples_stay_minimal():
    small = select_team("Pythonのバグを修正する")
    assert small["selected_role_keys"] == ["software_engineer", "qa_engineer"]
    normal = select_team("FastAPIのエンドポイントを追加する")
    assert normal["selected_role_keys"] == [
        "cto",
        "product_manager",
        "software_engineer",
        "qa_engineer",
    ]
    security = select_team("認証とDBのセキュリティを強化する")
    assert security["selected_role_keys"] == [
        "cto",
        "software_engineer",
        "qa_engineer",
        "security_engineer",
        "devops_engineer",
    ]
    assert security["team_size"] == 5
    assert "ceo" not in security["selected_role_keys"]
    assert "product_manager" not in security["selected_role_keys"]


def test_high_risk_auth_task_adds_security_and_devops_with_approval():
    selection = select_team("認証機能を追加し、外部公開と削除を実装する")
    assert selection["task_type"] == "security"
    assert selection["risk"]["level"] == "high"
    assert selection["risk"]["requires_user_approval"] is True
    assert set(selection["selected_role_keys"]) == {
        "cto",
        "software_engineer",
        "qa_engineer",
        "security_engineer",
        "devops_engineer",
    }
    assert selection["team_size"] == 5
    assert "ceo" not in selection["selected_role_keys"]
    assert selection["safety"]["high_risk_requires_approval"] is True
    assert selection["safety"]["safety_rules_relaxed"] is False
    assert "safety_invariants" in selection["safety"]
    assert selection["safety"]["safety_invariants"]


def test_high_complexity_webapp_selects_all_eight_roles():
    task = (
        "認証付きの複数画面の筋トレ管理Webアプリを"
        "React + FastAPI + SQLite + Docker Composeで作る"
    )
    selection = select_team(task)
    assert selection["task_type"] == "webapp"
    assert selection["difficulty"]["level"] == "high"
    assert selection["risk"]["level"] == "high"
    assert set(selection["selected_role_keys"]) == set(ROLE_KEYS)
    assert selection["team_size"] == 8
    assert selection["excluded_roles"] == []
    assert selected_role_keys(selection) == selection["selected_role_keys"]
    assert selection["risk"]["requires_user_approval"] is True
    assert all(key in ROLES for key in selection["selected_role_keys"])
    assert len(set(selection["selected_role_keys"])) == 8


def test_sensitive_file_and_test_failure_raise_difficulty_and_risk():
    selection = select_team(
        "設定ファイルを更新する",
        files=["src/settings.py", ".env", "frontend.tsx"],
        tests_failed=True,
    )
    assert selection["difficulty"]["level"] in ("low", "medium", "high")
    assert "tests_failed" in selection["difficulty"]["signals"]
    assert selection["risk"]["level"] == "high"
    assert selection["risk"]["requires_user_approval"] is True
    assert "security_engineer" in selection["selected_role_keys"]
    assert "ceo" not in selection["selected_role_keys"]
    assert "product_manager" in selection["selected_role_keys"]


def test_select_team_rejects_empty_task_and_invalid_files():
    with pytest.raises(TeamSelectionError):
        select_team("   ")
    with pytest.raises(TeamSelectionError):
        select_team("タスク", files="README.md")
    with pytest.raises(TeamSelectionError):
        selected_role_keys({"selected_role_keys": ["unknown"]})
    with pytest.raises(TeamSelectionError):
        selected_role_keys({})


def test_design_review_and_autonomous_summary_record_team_selection():
    review = build_design_review("認証機能を追加し、pytest テストを書く").to_dict()
    selection = review["team_selection"]
    assert len(review["roles"]) == 8
    assert selection["task_type"] == "security"
    assert selection["risk"]["level"] == "high"
    assert "security_engineer" in selection["selected_role_keys"]
    assert review["coding_context"]["team_selection"] == selection
    assert selection["safety"]["safety_rules_relaxed"] is False

    summary = autonomous_summary(
        {
            "design_review": review,
            "status": "completed",
            "stage": "done",
            "finished_at": "2026-12-19T00:00:00+00:00",
        }
    )
    assert summary["team_type"] == "security"
    assert summary["team_risk"] == "high"
    assert summary["team_selected_roles"] == selection["selected_role_keys"]
    assert summary["team_size"] == selection["team_size"]
    assert summary["team_difficulty"] == selection["difficulty"]["level"]


def test_cli_team_json_and_design_includes_team(tmp_path, capsys):
    from ryotaos import coding_cli

    settings = _settings(tmp_path)
    args = SimpleNamespace(
        code_command="team",
        task="React + FastAPI + SQLiteで筋トレ管理Webアプリを作って",
        task_file=None,
        files=None,
        tests_failed=False,
        json=True,
    )
    assert coding_cli.run_coding(args, settings) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["task_type"] == "webapp"
    assert payload["team_size"] == 7
    assert "security_engineer" not in payload["selected_role_keys"]
    assert payload["difficulty"]["level"] == "high"
    assert payload["risk"]["level"] == "medium"

    human_args = SimpleNamespace(
        code_command="team",
        task="Pythonのバグを修正する",
        task_file=None,
        files=None,
        tests_failed=False,
        json=False,
    )
    assert coding_cli.run_coding(human_args, settings) == 0
    output = capsys.readouterr().out
    assert "動的チーム選択" in output
    assert "product_manager" in output
    assert "除外役職" in output

    design_args = SimpleNamespace(
        code_command="design",
        task="Pythonのバグを修正する",
        task_file=None,
        llm=False,
        team=True,
        json=True,
    )
    assert coding_cli.run_coding(design_args, settings) == 0
    design = json.loads(capsys.readouterr().out)
    assert design["team_selection"]["selected_role_keys"] == list(REQUIRED_ROLES)
