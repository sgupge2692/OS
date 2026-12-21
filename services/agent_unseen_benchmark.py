"""改善前後の比較に使う未見課題（holdout）ベンチマーク。

既存 Benchmark v2 の8課題とは別に、未公開の小規模課題を独立ワークスペースで実行する。
依存は Python 標準ライブラリと pytest のみで、外部ネットワークや有料 API は使わない。
"""

from __future__ import annotations

import json
from pathlib import Path

from core.config import Settings
from core.llm import LLMProvider
from services.agent_benchmark import BenchmarkCase, run_agent_benchmark

UNSEEN_BENCHMARK_VERSION = "2-holdout"
UNSEEN_SUITE = "unseen"

UNSEEN_BENCHMARK_CASES: tuple[BenchmarkCase, ...] = (
    BenchmarkCase(
        id="unseen_slug_bug",
        category="bug_fix",
        title="未見: スラッグ正規化のバグ修正",
        prompt=(
            "slugify_text.py の normalize_slug にあるバグを修正し、"
            "空白や記号を単一のハイフンに変換して前後を除去し、pytest を成功させてください。"
            "既存の公開関数とテストは変更しないでください。"
        ),
        files={
            "slugify_text.py": (
                "def normalize_slug(text: str) -> str:\n"
                "    return text\n"
            ),
            "test_slugify_text.py": (
                "from slugify_text import normalize_slug\n\n\n"
                "def test_normalize_slug():\n"
                "    assert normalize_slug('Hello World') == 'hello-world'\n"
                "    assert normalize_slug('  A  B ') == 'a-b'\n"
            ),
        },
        hidden_test=(
            "from slugify_text import normalize_slug\n\n\n"
            "def test_slug_cases():\n"
            "    assert normalize_slug('Hello, World!') == 'hello-world'\n"
            "    assert normalize_slug('  Test 123 ') == 'test-123'\n"
            "    assert normalize_slug('A--B') == 'a-b'\n"
            "    assert normalize_slug('') == ''\n"
        ),
    ),
    BenchmarkCase(
        id="unseen_exception_contract",
        category="bug_fix",
        title="未見: 例外契約を保つ検証バグ修正",
        prompt=(
            "parser.py の parse_age にあるバグを修正し、前後空白を許容しつつ、"
            "空文字・負数・数値以外の入力で ValueError を送出し、pytest を成功させてください。"
            "既存の公開関数名・引数・戻り値・例外と既存テストは変更しないでください。"
        ),
        files={
            "parser.py": (
                "def parse_age(value: str) -> int:\n"
                "    if not value.strip():\n"
                "        raise ValueError('empty')\n"
                "    return int(value)\n"
            ),
            "test_parser.py": (
                "import pytest\n"
                "from parser import parse_age\n\n\n"
                "def test_parse_age():\n"
                "    assert parse_age(' 42 ') == 42\n"
                "    with pytest.raises(ValueError):\n"
                "        parse_age('')\n"
                "    with pytest.raises(ValueError):\n"
                "        parse_age('-1')\n"
            ),
        },
        hidden_test=(
            "import pytest\n"
            "from parser import parse_age\n\n\n"
            "def test_parse_age_contract():\n"
            "    assert parse_age('0') == 0\n"
            "    assert parse_age(' 7 ') == 7\n"
            "    for bad in ('', '  ', '-1', 'abc'):\n"
            "        with pytest.raises(ValueError):\n"
            "            parse_age(bad)\n"
        ),
    ),
    BenchmarkCase(
        id="unseen_pagination_feature",
        category="feature",
        title="未見: ページネーション実装",
        prompt=(
            "pagination.py の paginate を実装し、page と page_size に応じた items と "
            "total_pages を返し、pytest を成功させてください。"
            "既存の公開関数名・引数・戻り値と既存テストを維持してください。"
        ),
        files={
            "pagination.py": (
                "def paginate(items: list, page: int, page_size: int) -> dict:\n"
                "    return {'items': items, 'page': page, 'total_pages': 1}\n"
            ),
            "test_pagination.py": (
                "from pagination import paginate\n\n\n"
                "def test_paginate():\n"
                "    result = paginate([1, 2, 3, 4, 5], page=2, page_size=2)\n"
                "    assert result['items'] == [3, 4]\n"
                "    assert result['page'] == 2\n"
                "    assert result['total_pages'] == 3\n"
            ),
        },
        hidden_test=(
            "from pagination import paginate\n\n\n"
            "def test_paginate_cases():\n"
            "    assert paginate([1, 2, 3], 1, 2)['items'] == [1, 2]\n"
            "    assert paginate([1, 2, 3], 2, 2)['items'] == [3]\n"
            "    assert paginate([1, 2, 3], 2, 2)['total_pages'] == 2\n"
            "    assert paginate([], 1, 2)['total_pages'] == 0\n"
            "    assert paginate([1, 2, 3], 3, 2)['items'] == []\n"
        ),
    ),
    BenchmarkCase(
        id="unseen_stats_module",
        category="generation",
        title="未見: 統計モジュール作成",
        prompt=(
            "stats.py に mean(values) と median(values) を実装し、"
            "空リストでは ValueError を送出し、pytest を成功させてください。"
            "既存テストは変更しないでください。"
        ),
        files={
            "test_stats.py": (
                "import pytest\n"
                "from stats import mean, median\n\n\n"
                "def test_stats():\n"
                "    assert mean([1, 2, 3]) == 2\n"
                "    assert median([1, 2, 3]) == 2\n"
                "    with pytest.raises(ValueError):\n"
                "        mean([])\n"
            ),
        },
        hidden_test=(
            "import pytest\n"
            "from stats import mean, median\n\n\n"
            "def test_stats_values():\n"
            "    assert mean([2, 4, 6]) == 4\n"
            "    assert median([1, 3, 2]) == 2\n"
            "    assert median([1, 2, 3, 4]) == 2.5\n"
            "    for function in (mean, median):\n"
            "        with pytest.raises(ValueError):\n"
            "            function([])\n"
        ),
    ),
)

UNSEEN_CASE_BY_ID = {case.id: case for case in UNSEEN_BENCHMARK_CASES}


def validate_unseen_benchmark_spec() -> dict:
    from services.agent_benchmark import validate_benchmark_spec

    validation = validate_benchmark_spec(UNSEEN_BENCHMARK_CASES)
    validation["benchmark_version"] = UNSEEN_BENCHMARK_VERSION
    return validation


def list_unseen_benchmark_cases() -> list[dict]:
    from services.agent_benchmark import CASE_ACCEPTANCE_CRITERIA, _hidden_test_digest

    return [
        {
            "id": case.id,
            "category": case.category,
            "title": case.title,
            "runner": case.runner,
            "seed_files": sorted(case.files),
            "acceptance_criteria": list(CASE_ACCEPTANCE_CRITERIA.get(case.id, ())),
            "hidden_test_digest": _hidden_test_digest(case),
            "benchmark_version": UNSEEN_BENCHMARK_VERSION,
        }
        for case in UNSEEN_BENCHMARK_CASES
    ]


def run_unseen_benchmark(
    settings: Settings,
    *,
    model: str,
    workspace_prefix: str | None = None,
    case_ids: list[str] | None = None,
    provider: LLMProvider | None = None,
    max_steps: int = 8,
    max_fixes: int = 3,
    timeout_sec: float = 180.0,
    tool_prompt_profile: str = "standard",
) -> dict:
    report = run_agent_benchmark(
        settings,
        model=model,
        workspace_prefix=workspace_prefix,
        case_ids=case_ids,
        provider=provider,
        max_steps=max_steps,
        max_fixes=max_fixes,
        timeout_sec=timeout_sec,
        tool_prompt_profile=tool_prompt_profile,
        cases=UNSEEN_BENCHMARK_CASES,
        suite=UNSEEN_SUITE,
    )
    report["benchmark_version"] = UNSEEN_BENCHMARK_VERSION
    report["suite"] = UNSEEN_SUITE
    report["conditions"]["suite"] = UNSEEN_SUITE
    report["conditions"]["benchmark_version"] = UNSEEN_BENCHMARK_VERSION
    Path(report["report_file"]).write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return report
