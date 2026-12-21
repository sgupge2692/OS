from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from core.config import Settings
from services.agent_unseen_benchmark import (
    UNSEEN_BENCHMARK_CASES,
    UNSEEN_BENCHMARK_VERSION,
    list_unseen_benchmark_cases,
    run_unseen_benchmark,
    validate_unseen_benchmark_spec,
)

REFERENCE_SOLUTIONS: dict[str, dict[str, str]] = {
    "unseen_slug_bug": {
        "slugify_text.py": (
            "import re\n\n\n"
            "def normalize_slug(text: str) -> str:\n"
            "    return re.sub(r'[^a-z0-9]+', '-', text.lower()).strip('-')\n"
        ),
    },
    "unseen_exception_contract": {
        "parser.py": (
            "def parse_age(value: str) -> int:\n"
            "    stripped = value.strip()\n"
            "    if not stripped:\n"
            "        raise ValueError('empty')\n"
            "    try:\n"
            "        age = int(stripped)\n"
            "    except ValueError as exc:\n"
            "        raise ValueError('not a number') from exc\n"
            "    if age < 0:\n"
            "        raise ValueError('negative')\n"
            "    return age\n"
        ),
    },
    "unseen_pagination_feature": {
        "pagination.py": (
            "def paginate(items: list, page: int, page_size: int) -> dict:\n"
            "    total_pages = (\n"
            "        (len(items) + page_size - 1) // page_size if page_size > 0 else 0\n"
            "    )\n"
            "    start = (page - 1) * page_size\n"
            "    return {\n"
            "        'items': items[start:start + page_size] if page_size > 0 else [],\n"
            "        'page': page,\n"
            "        'total_pages': total_pages,\n"
            "    }\n"
        ),
    },
    "unseen_stats_module": {
        "stats.py": (
            "def mean(values: list[float]) -> float:\n"
            "    if not values:\n"
            "        raise ValueError('empty')\n"
            "    return sum(values) / len(values)\n\n\n"
            "def median(values: list[float]) -> float:\n"
            "    if not values:\n"
            "        raise ValueError('empty')\n"
            "    ordered = sorted(values)\n"
            "    middle = len(ordered) // 2\n"
            "    if len(ordered) % 2:\n"
            "        return ordered[middle]\n"
            "    return (ordered[middle - 1] + ordered[middle]) / 2\n"
        ),
    },
}


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


def test_unseen_cases_validate_and_reference_solutions_pass_hidden_tests(tmp_path):
    validation = validate_unseen_benchmark_spec()
    assert validation["ok"] is True
    assert validation["benchmark_version"] == UNSEEN_BENCHMARK_VERSION
    assert len(validation["checked_cases"]) == 4
    assert len({case.id for case in UNSEEN_BENCHMARK_CASES}) == 4
    assert all(case["acceptance_criteria"] for case in list_unseen_benchmark_cases())

    for case in UNSEEN_BENCHMARK_CASES:
        workspace = tmp_path / case.id
        workspace.mkdir()
        for relative, content in case.files.items():
            target = workspace / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        baseline = subprocess.run(
            [sys.executable, "-m", "pytest", "-q"],
            cwd=workspace,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert baseline.returncode != 0, case.id
        for relative, content in REFERENCE_SOLUTIONS[case.id].items():
            target = workspace / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        public = subprocess.run(
            [sys.executable, "-m", "pytest", "-q"],
            cwd=workspace,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert public.returncode == 0, (case.id, public.stdout, public.stderr)
        (workspace / "benchmark_hidden_test.py").write_text(
            case.hidden_test, encoding="utf-8"
        )
        hidden = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-o",
                "addopts=",
                "-q",
                "benchmark_hidden_test.py",
            ],
            cwd=workspace,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert hidden.returncode == 0, (case.id, hidden.stdout, hidden.stderr)


def test_run_unseen_benchmark_marks_suite_version(tmp_path, monkeypatch):
    import services.agent_benchmark as mod

    def fake_agent(settings_arg, provider_arg, model_arg, workspace_arg, prompt_arg, **kwargs):
        workspace = Path(workspace_arg)
        case_id = workspace.name
        written = []
        for relative, content in REFERENCE_SOLUTIONS.get(case_id, {}).items():
            target = workspace / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            written.append(relative)
        return {
            "status": "completed",
            "summary": "fixed",
            "workspace": str(workspace),
            "model": model_arg,
            "steps": 2,
            "tool_calls": [{"tool": "run_tests", "ok": True}],
            "files_changed": written,
            "tests": [{"outcome": "passed", "ok": True}],
            "fixes": 0,
            "duplicate_calls": 0,
            "errors": [],
            "duration_ms": 10,
            "llm_calls": 2,
            "tokens_in": 10,
            "tokens_out": 5,
            "inference_ms": 8,
            "completion_verification": {"ok": True, "reasons": []},
            "completion_rejections": [],
            "step_budget": {
                "max_steps": 4,
                "used_steps": 2,
                "remaining_steps": 2,
                "replans": 0,
                "context_summaries": 0,
            },
        }

    monkeypatch.setattr(mod, "_run_case_agent", fake_agent)
    report = run_unseen_benchmark(
        _settings(tmp_path),
        model="test-model",
        workspace_prefix="unseen-check",
        case_ids=["unseen_stats_module"],
        provider=object(),
        max_steps=4,
    )
    assert report["suite"] == "unseen"
    assert report["benchmark_version"] == UNSEEN_BENCHMARK_VERSION
    assert report["conditions"]["suite"] == "unseen"
    assert report["conditions"]["benchmark_version"] == UNSEEN_BENCHMARK_VERSION
    assert report["cases"][0]["id"] == "unseen_stats_module"
    assert report["cases"][0]["task_success"] is True
    saved = json.loads(Path(report["report_file"]).read_text(encoding="utf-8"))
    assert saved["benchmark_version"] == UNSEEN_BENCHMARK_VERSION
