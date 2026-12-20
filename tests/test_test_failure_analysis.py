from __future__ import annotations

from core.test_failure_analysis import (
    analyze_test_failure,
    extract_code_snippet,
    format_test_failure_analysis,
)

SAMPLE_PYTEST_OUTPUT = """\
...F.

=================================== FAILURES ===================================
_________________________________ test_add ______________________________________
test_calc.py:8: in test_add
    assert add(2, 3) == 5
calc.py:2: in add
    return a - b
E       assert -1 == 5
E       AssertionError
test_calc.py:8: AssertionError
____________________________ test_multiply ____________________________________
test_calc.py:12: in test_multiply
    assert multiply(2, 3) == 6
E       assert -2 == 6
E       AssertionError
test_calc.py:12: AssertionError
=========================== short test summary info ============================
FAILED test_calc.py::test_add - AssertionError: assert -1 == 5
FAILED test_calc.py::test_multiply - AssertionError: assert -2 == 6
2 failed, 1 passed in 0.05s
"""


def test_analysis_extracts_failed_tests_locations_and_related_code(tmp_path):
    (tmp_path / "calc.py").write_text(
        "def add(a, b):\n    return a - b\n\n\n"
        "def multiply(a, b):\n    return a - b\n",
        encoding="utf-8",
    )
    (tmp_path / "test_calc.py").write_text(
        "from calc import add, multiply\n\n\n"
        "def test_add():\n"
        "    result = add(2, 3)\n"
        "    expected = 5\n"
        "    # keep assertion on its own line\n"
        "    assert result == expected\n\n\n"
        "def test_multiply():\n"
        "    assert multiply(2, 3) == 6\n",
        encoding="utf-8",
    )
    analysis = analyze_test_failure(SAMPLE_PYTEST_OUTPUT, tmp_path)

    assert analysis["failure_count"] == 2
    assert analysis["analysis_complete"] is True
    assert analysis["raw_output_available"] is True
    assert analysis["signature"]
    first, second = analysis["failed_tests"]
    assert first["name"] == "test_calc.py::test_add"
    assert first["test_name"] == "test_add"
    assert first["file"] == "test_calc.py"
    assert first["line"] == 8
    assert first["error_type"] == "AssertionError"
    assert "assert result == expected" in first["message"] or "-1" in first["message"]
    snippet_paths = {item["path"] for item in first["related_snippets"]}
    assert "calc.py" in snippet_paths
    assert "test_calc.py" in snippet_paths
    calc_snippet = next(
        item for item in first["related_snippets"] if item["path"] == "calc.py"
    )
    assert calc_snippet["line"] == 2
    assert "return a - b" in calc_snippet["snippet"]
    assert second["name"] == "test_calc.py::test_multiply"
    assert second["line"] == 12
    formatted = format_test_failure_analysis(analysis)
    assert "test_calc.py::test_add" in formatted
    assert "calc.py" in formatted
    assert "signature=" in formatted


def test_analysis_handles_short_summary_without_traceback(tmp_path):
    (tmp_path / "test_app.py").write_text(
        "def test_one():\n    assert 1 == 2\n", encoding="utf-8"
    )
    analysis = analyze_test_failure(
        "FAILED tests/test_app.py::test_one - AssertionError: assert 1 == 2\n",
        tmp_path,
    )
    assert analysis["failure_count"] == 1
    item = analysis["failed_tests"][0]
    assert item["name"] == "tests/test_app.py::test_one"
    assert item["error_type"] == "AssertionError"
    assert item["message"] == "assert 1 == 2"


def test_analysis_ignores_outside_workspace_and_redacts_secrets(tmp_path):
    outside = tmp_path.parent / "outside_failure.py"
    outside.write_text("token = 'secret-value'\n", encoding="utf-8")
    assert extract_code_snippet(tmp_path, str(outside), 1) is None
    analysis = analyze_test_failure(
        "FAILED test_app.py::test_secret - AssertionError: api_key='abcd1234'\n",
        tmp_path,
    )
    assert analysis["failure_count"] == 1
    serialized = str(analysis)
    assert "abcd1234" not in serialized
    assert "REDACTED" in serialized
    assert str(outside) not in str(analysis)


def test_analysis_on_empty_or_passing_output(tmp_path):
    analysis = analyze_test_failure("1 passed in 0.01s\n", tmp_path)
    assert analysis["failure_count"] == 0
    assert analysis["analysis_complete"] is False
    assert analysis["failed_tests"] == []
    assert format_test_failure_analysis(analysis).startswith("失敗テスト分析: 0 件")
