from __future__ import annotations

import json
from pathlib import Path

import pytest

from agents.multi_agent_review import (
    ALL_REVIEW_ROLES,
    BASE_ROLES,
    IMPORTANT_ROLES,
    ReviewError,
    parse_test_results,
    review_change,
)
from core.agent_roles import OPINION_FIELDS
from core.config import Settings
from ryotaos.cli import main


def make_diff(path: str, added: list[str], removed: list[str] | None = None) -> str:
    removed = removed or []
    lines = [f"diff --git a/{path} b/{path}"]
    if not removed:
        lines.append("new file mode 100644")
        lines.extend(["--- /dev/null", f"+++ b/{path}"])
    else:
        lines.extend([f"--- a/{path}", f"+++ b/{path}"])
    lines.append("@@ -1,1 +1,1 @@")
    lines.extend(f"-{line}" for line in removed)
    lines.extend(f"+{line}" for line in added)
    return "\n".join(lines) + "\n"


def test_clean_change_is_approved_by_base_roles():
    diff = (
        make_diff("services/widget.py", ["def hello():", "    return 'hi'"])
        + make_diff("tests/test_widget.py", ["def test_hello():", "    assert True"])
        + make_diff("docs/widget.md", ["# Widget"])
    )
    result = review_change(diff, "433 passed in 32.50s")

    assert result.important is False
    assert result.roles == BASE_ROLES
    assert set(IMPORTANT_ROLES).isdisjoint(result.roles)
    assert result.decision == "approve"
    assert result.requires_user_approval is False
    assert result.tests.passed == 433
    for review in result.reviews:
        payload = review.to_dict()
        assert payload["role"] == review.role
        assert payload["role_name"]
        assert payload["evaluation"]
        assert payload["rationale"]
        assert isinstance(payload["concerns"], list)
        assert isinstance(payload["alternatives"], list)
        assert payload["alternatives"]
        assert payload["recommendation"] == "approve"
        assert set(payload["opinion"]) == set(OPINION_FIELDS)


def test_failed_tests_request_changes():
    diff = make_diff("services/widget.py", ["value = 1"]) + make_diff(
        "tests/test_widget.py", ["def test_widget():", "    assert False"]
    )
    result = review_change(diff, "10 passed, 2 failed")

    assert result.tests.failed == 2
    assert result.decision == "request_changes"
    qa = next(r for r in result.reviews if r.role == "qa_engineer")
    assert qa.recommendation == "request_changes"
    assert any("失敗" in concern for concern in qa.concerns)


def test_missing_test_evidence_requests_changes():
    result = review_change(make_diff("services/widget.py", ["value = 1"]))

    assert result.tests.has_evidence is False
    assert result.decision == "request_changes"
    qa = next(r for r in result.reviews if r.role == "qa_engineer")
    assert qa.recommendation == "request_changes"
    assert any("テスト結果" in concern for concern in qa.concerns)


def test_important_path_includes_security_and_devops():
    diff = make_diff(".github/workflows/ci.yml", ["- run: pytest"])
    result = review_change(diff, "10 passed")

    assert result.important is True
    assert result.roles == ALL_REVIEW_ROLES
    assert set(IMPORTANT_ROLES) <= set(result.roles)
    devops = next(r for r in result.reviews if r.role == "devops_engineer")
    assert any("Docker / CI" in concern for concern in devops.concerns)


def test_explicit_important_flag_adds_roles():
    diff = make_diff("services/widget.py", ["value = 1"]) + make_diff(
        "tests/test_widget.py", ["def test_widget():", "    assert True"]
    )
    result = review_change(diff, "10 passed", important=True)

    assert result.roles == ALL_REVIEW_ROLES
    assert len(result.reviews) == 6


def test_risky_pattern_requires_user_approval():
    diff = make_diff(
        "services/bad.py",
        ['os.system("echo hi")', 'HOST = "0.0.0.0"'],
    )
    result = review_change(diff, "3 passed")

    security = next(r for r in result.reviews if r.role == "security_engineer")
    assert result.important is True
    assert security.recommendation == "needs_user_approval"
    assert security.requires_user_approval is True
    assert security.risk == "high"
    assert result.decision == "needs_user_approval"
    assert result.requires_user_approval is True


def test_secret_like_hardcode_requires_approval():
    diff = make_diff("services/settings.py", ['password = "example"'])
    result = review_change(diff, "5 passed")

    security = next(r for r in result.reviews if r.role == "security_engineer")
    assert security.requires_user_approval is True
    assert any("秘密情報" in concern for concern in security.concerns)


def test_deleted_file_includes_security_and_requires_approval():
    diff = (
        "diff --git a/old.py b/old.py\n"
        "deleted file mode 100644\n"
        "--- a/old.py\n"
        "+++ /dev/null\n"
        "@@ -1 +0,0 @@\n"
        "-value = 1\n"
    )
    result = review_change(diff, "1 passed")

    assert result.important is True
    security = next(r for r in result.reviews if r.role == "security_engineer")
    assert security.requires_user_approval is True
    assert any("削除" in concern for concern in security.concerns)


def test_docs_and_tests_mentions_do_not_trigger_risky_findings():
    diff = make_diff("docs/guide.md", ['shell=True and os.system("x") の例']) + make_diff(
        "tests/test_example.py", ['os.system("echo test")', 'HOST = "0.0.0.0"']
    )
    result = review_change(diff, "2 passed", important=True)

    security = next(r for r in result.reviews if r.role == "security_engineer")
    assert security.requires_user_approval is False
    assert not any("シェル実行" in concern for concern in security.concerns)
    assert not any("全インターフェース" in concern for concern in security.concerns)


def test_dependency_change_flagged_by_devops():
    diff = make_diff("requirements.txt", ["fastapi>=0.115,<1"])
    result = review_change(diff, "1 passed")

    devops = next(r for r in result.reviews if r.role == "devops_engineer")
    assert any("依存関係" in concern for concern in devops.concerns)
    assert devops.recommendation == "approve_with_comments"


def test_parse_test_results_supports_errors_and_overrides():
    parsed = parse_test_results("3 passed, 1 failed, 2 errors in 1.2s")
    assert (parsed.passed, parsed.failed, parsed.errors) == (3, 1, 2)
    overridden = parse_test_results("3 passed", passed=10, failed=0)
    assert overridden.passed == 10
    assert overridden.has_evidence is True


def test_rejects_empty_diff():
    with pytest.raises(ReviewError):
        review_change("   ")


def test_cli_json_output(tmp_path, capsys):
    diff_path = tmp_path / "change.diff"
    diff_path.write_text(
        make_diff("services/widget.py", ["value = 1"])
        + make_diff("tests/test_widget.py", ["def test_widget():", "    assert True"]),
        encoding="utf-8",
    )
    log_path = tmp_path / "tests.log"
    log_path.write_text("12 passed in 3.0s\n", encoding="utf-8")
    settings = Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )

    rc = main(
        [
            "review",
            "--diff",
            str(diff_path),
            "--test-log",
            str(log_path),
            "--json",
        ],
        settings=settings,
    )

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["decision"] in ("approve", "approve_with_comments")
    assert len(payload["reviews"]) == 4
    assert all("rationale" in review for review in payload["reviews"])


def test_cli_missing_diff_file(tmp_path, capsys):
    settings = Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )
    rc = main(["review", "--diff", str(tmp_path / "missing.diff")], settings=settings)
    assert rc == 2
    assert "見つかりません" in capsys.readouterr().err


def test_cli_stdin_diff(tmp_path, monkeypatch, capsys):
    import io

    monkeypatch.setattr(
        "sys.stdin",
        io.StringIO(make_diff("docs/note.md", ["# note"])),
    )
    settings = Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )
    rc = main(
        ["review", "--diff", "-", "--tests-passed", "1", "--json"],
        settings=settings,
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["tests"]["passed"] == 1


def test_review_module_has_no_llm_or_network_imports():
    source = Path("agents/multi_agent_review.py").read_text(encoding="utf-8")
    assert "core.llm" not in source
    assert "requests" not in source
    assert "urllib" not in source
