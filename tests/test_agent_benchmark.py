from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.config import Settings
from services.agent_benchmark import (
    BENCHMARK_CASES,
    BENCHMARK_CHANGELOG,
    BENCHMARK_VERSION,
    CASE_ACCEPTANCE_CRITERIA,
    BenchmarkError,
    list_benchmark_cases,
    run_agent_benchmark,
    validate_benchmark_spec,
)


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


REFERENCE_SOLUTIONS: dict[str, dict[str, str]] = {
    "python_bug_fix": {
        "calculator.py": (
            "def apply_discount(price: float, percent: float) -> float:\n"
            "    return price - (price * percent / 100)\n"
        ),
    },
    "pytest_failure_investigation": {
        "inventory.py": (
            "def add_item(inventory: dict[str, int], name: str, qty: int) -> int:\n"
            "    inventory[name] = inventory.get(name, 0) + qty\n"
            "    return inventory[name]\n"
        ),
    },
    "fastapi_endpoint": {
        "app.py": (
            "from fastapi import FastAPI, HTTPException\n\n"
            "app = FastAPI()\n\n\n"
            "@app.get('/health')\n"
            "def health():\n"
            "    return {'status': 'ok'}\n\n\n"
            "@app.get('/items/{item_id}')\n"
            "def get_item(item_id: int):\n"
            "    if item_id < 1 or item_id > 100:\n"
            "        raise HTTPException(status_code=404, detail='not found')\n"
            "    return {'item_id': item_id, 'name': f'item-{item_id}'}\n"
        ),
    },
    "sqlite_crud": {
        "tasks.py": (
            "from __future__ import annotations\n\n"
            "import sqlite3\n\n\n"
            "class TaskRepository:\n"
            "    def __init__(self, db_path: str) -> None:\n"
            "        self.db_path = db_path\n\n"
            "    def _connect(self) -> sqlite3.Connection:\n"
            "        connection = sqlite3.connect(self.db_path)\n"
            "        connection.row_factory = sqlite3.Row\n"
            "        return connection\n\n"
            "    def init_db(self) -> None:\n"
            "        with self._connect() as connection:\n"
            "            connection.execute(\n"
            "                'CREATE TABLE IF NOT EXISTS tasks ('\n"
            "                'id INTEGER PRIMARY KEY AUTOINCREMENT, '\n"
            "                'title TEXT NOT NULL, '\n"
            "                'completed INTEGER NOT NULL DEFAULT 0)'\n"
            "            )\n\n"
            "    def create_task(self, title: str) -> int:\n"
            "        with self._connect() as connection:\n"
            "            cursor = connection.execute(\n"
            "                'INSERT INTO tasks (title) VALUES (?)', (title,)\n"
            "            )\n"
            "            return int(cursor.lastrowid)\n\n"
            "    def list_tasks(self) -> list[dict]:\n"
            "        with self._connect() as connection:\n"
            "            rows = connection.execute(\n"
            "                'SELECT id, title, completed FROM tasks ORDER BY id'\n"
            "            ).fetchall()\n"
            "        return [\n"
            "            {'id': row['id'], 'title': row['title'], 'completed': bool(row['completed'])}\n"
            "            for row in rows\n"
            "        ]\n\n"
            "    def update_task(self, task_id: int, title=None, completed=None) -> bool:\n"
            "        updates = []\n"
            "        params = []\n"
            "        if title is not None:\n"
            "            updates.append('title = ?')\n"
            "            params.append(title)\n"
            "        if completed is not None:\n"
            "            updates.append('completed = ?')\n"
            "            params.append(1 if completed else 0)\n"
            "        if not updates:\n"
            "            return False\n"
            "        params.append(task_id)\n"
            "        with self._connect() as connection:\n"
            "            cursor = connection.execute(\n"
            "                f\"UPDATE tasks SET {', '.join(updates)} WHERE id = ?\", params\n"
            "            )\n"
            "            return cursor.rowcount > 0\n\n"
            "    def delete_task(self, task_id: int) -> bool:\n"
            "        with self._connect() as connection:\n"
            "            cursor = connection.execute('DELETE FROM tasks WHERE id = ?', (task_id,))\n"
            "            return cursor.rowcount > 0\n"
        ),
    },
    "react_component": {
        "src/WorkoutForm.tsx": (
            "import { useState, type FormEvent } from \"react\";\n\n"
            "type WorkoutFormProps = {\n"
            "  onSubmit: (workout: { exercise: string; weightKg: number; reps: number }) => void;\n"
            "};\n\n"
            "export function WorkoutForm({ onSubmit }: WorkoutFormProps) {\n"
            "  const [exercise, setExercise] = useState(\"\");\n"
            "  const [weightKg, setWeightKg] = useState(0);\n"
            "  const [reps, setReps] = useState(0);\n\n"
            "  function submit(event: FormEvent) {\n"
            "    event.preventDefault();\n"
            "    onSubmit({\n"
            "      exercise: exercise.trim(),\n"
            "      weightKg: Number(weightKg),\n"
            "      reps: Number(reps),\n"
            "    });\n"
            "  }\n\n"
            "  return (\n"
            "    <form onSubmit={submit}>\n"
            "      <input value={exercise} "
            "onChange={(event) => setExercise(event.target.value)} required />\n"
            "      <input type=\"number\" value={weightKg} "
            "onChange={(event) => setWeightKg(Number(event.target.value))} required />\n"
            "      <input type=\"number\" value={reps} "
            "onChange={(event) => setReps(Number(event.target.value))} required />\n"
            "      <button type=\"submit\">追加</button>\n"
            "    </form>\n"
            "  );\n"
            "}\n"
        ),
    },
    "typescript_type_fix": {
        "src/types.ts": (
            "export type Workout = {\n"
            "  id: number;\n"
            "  exercise: string;\n"
            "  weightKg: number;\n"
            "  reps: number;\n"
            "};\n"
        ),
    },
    "refactoring": {
        "pricing.py": (
            "def apply_discount(price: float, percent: float) -> float:\n"
            "    return price - (price * percent / 100)\n\n\n"
            "def apply_tax(amount: float, tax_percent: float) -> float:\n"
            "    return amount + (amount * tax_percent / 100)\n"
        ),
        "legacy.py": (
            "from pricing import apply_discount, apply_tax\n\n\n"
            "def discounted_price(price: float, percent: float) -> float:\n"
            "    return apply_discount(price, percent)\n\n\n"
            "def taxed_price(price: float, percent: float, tax_percent: float) -> float:\n"
            "    return apply_tax(apply_discount(price, percent), tax_percent)\n"
        ),
    },
}


def _fake_agent(settings_arg, provider_arg, model_arg, workspace_arg, prompt_arg, **kwargs):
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
        "fixes": 1,
        "duplicate_calls": 0,
        "errors": [],
        "duration_ms": 250,
        "llm_calls": 2,
        "tokens_in": 100,
        "tokens_out": 50,
        "inference_ms": 200,
    }


def test_benchmark_case_catalog_covers_eight_required_tasks():
    cases = list_benchmark_cases()
    assert len(cases) == 8
    assert len({case["id"] for case in cases}) == 8
    assert len({case["category"] for case in cases}) >= 6
    assert {case["runner"] for case in cases} == {"agent", "webapp_generator"}
    by_id = {case.id: case for case in BENCHMARK_CASES}
    assert by_id["fastapi_endpoint"].files["fastapi.py"]
    assert by_id["web_app_generation"].runner == "webapp_generator"


def test_benchmark_v2_spec_is_consistent_and_does_not_leak_hidden_tests():
    validation = validate_benchmark_spec()
    assert BENCHMARK_VERSION == "2"
    assert validation["ok"] is True
    assert len(validation["checked_cases"]) == 8
    assert BENCHMARK_CHANGELOG[-1]["version"] == BENCHMARK_VERSION
    cases = list_benchmark_cases()
    assert all(case["acceptance_criteria"] for case in cases)
    assert all(case["hidden_test_digest"] for case in cases)
    react = next(case for case in BENCHMARK_CASES if case.id == "react_component")
    assert 'type="number"' in react.prompt
    assert 'assert \'type="number"\' in source' not in react.prompt
    refactor = next(case for case in BENCHMARK_CASES if case.id == "refactoring")
    assert "公開関数名" in refactor.prompt
    assert "既存テストは変更しない" in refactor.prompt


def test_benchmark_spec_validation_rejects_public_spec_hidden_test_mismatch():
    from dataclasses import replace

    react = next(case for case in BENCHMARK_CASES if case.id == "react_component")
    broken = replace(
        react,
        prompt=(
            "React + TypeScript で src/WorkoutForm.tsx を実装してください。"
            "props は onSubmit。controlled input を useState で持ち、"
            "value と onChange で制御し、送信時に Number(...) で数値変換してください。"
        ),
    )
    with pytest.raises(BenchmarkError, match="type=\"number\""):
        validate_benchmark_spec((broken,))


def test_benchmark_record_v2_conditions_model_details_and_history(tmp_path, monkeypatch):
    import services.agent_benchmark as mod

    settings = _settings(tmp_path)
    monkeypatch.setattr(mod, "_run_case_agent", _fake_agent)
    monkeypatch.setattr(
        mod,
        "_ollama_model_metadata",
        lambda model: (
            {"available": True, "models": 1},
            {
                "name": model,
                "digest": "digest-v2",
                "size_bytes": 9_000_000_000,
                "details": {"parameter_size": "14.8B", "quantization_level": "Q4_K_M"},
                "capabilities": ["completion", "tools"],
                "family": "qwen2",
                "parameter_size": "14.8B",
                "quantization": "Q4_K_M",
                "context_length": 32768,
                "runtime_context_length": 8192,
            },
        ),
    )
    report = run_agent_benchmark(
        settings,
        model="qwen-test:14b",
        workspace_prefix="bench-v2-metadata",
        case_ids=["react_component", "refactoring"],
    )
    assert report["benchmark_version"] == BENCHMARK_VERSION
    assert report["benchmark_changes"]
    conditions = report["conditions"]
    assert conditions["benchmark_version"] == BENCHMARK_VERSION
    assert conditions["spec_validation"]["ok"] is True
    assert len(conditions["benchmark_changelog"]) >= 2
    details = conditions["model_details"]
    assert details["quantization"] == "Q4_K_M"
    assert details["parameter_size"] == "14.8B"
    assert details["context_length"] == 32768
    assert details["runtime_context_length"] == 8192
    for case in report["cases"]:
        assert case["benchmark_version"] == BENCHMARK_VERSION
        assert case["acceptance_criteria"] == list(CASE_ACCEPTANCE_CRITERIA[case["id"]])
        evaluation = case["evaluation_conditions"]
        assert evaluation["hidden_test_digest"]
        assert evaluation["seed_digest"]
        assert evaluation["max_steps"] == 8
        assert evaluation["max_fixes"] == 3
        assert evaluation["runner"] == case["runner"]
        assert evaluation["public_prompt"] == case["prompt"]


def test_benchmark_probes_ollama_context_length_without_guessing(monkeypatch):
    import services.agent_benchmark as mod

    monkeypatch.setattr(
        mod,
        "_local_ollama_post",
        lambda path, payload, timeout=2.0: {
            "model_info": {"qwen2.context_length": 32768, "general.architecture": "qwen2"}
        },
    )
    assert mod._ollama_model_context_length("qwen2.5-coder:14b") == 32768
    monkeypatch.setattr(mod, "_local_ollama_post", lambda path, payload, timeout=2.0: None)
    assert mod._ollama_model_context_length("qwen2.5-coder:14b") is None


def test_benchmark_default_max_fixes_is_three(tmp_path, monkeypatch):
    import inspect

    import services.agent_benchmark as mod

    assert inspect.signature(mod.run_agent_benchmark).parameters["max_fixes"].default == 3
    settings = _settings(tmp_path)
    monkeypatch.setattr(mod, "_run_case_agent", _fake_agent)
    report = run_agent_benchmark(
        settings,
        model="test-model",
        workspace_prefix="bench-default-fixes",
        provider=object(),
        case_ids=["python_bug_fix"],
    )
    assert report["conditions"]["max_fixes"] == 3


def test_benchmark_runs_all_cases_in_isolated_workspaces_and_saves_report(tmp_path, monkeypatch):
    import services.agent_benchmark as mod

    settings = _settings(tmp_path)
    monkeypatch.setattr(mod, "_run_case_agent", _fake_agent)

    report = run_agent_benchmark(
        settings,
        model="test-model",
        workspace_prefix="bench-all",
        provider=object(),
        max_steps=4,
        max_fixes=1,
        timeout_sec=30,
    )

    assert report["summary"]["cases_total"] == 8
    assert report["summary"]["tasks_succeeded"] == 8
    assert report["summary"]["task_success_rate"] == 1.0
    assert report["summary"]["test_success_rate"] == 1.0
    assert report["summary"]["tests_failed"] == 0
    assert report["summary"]["tests_errors"] == 0
    assert report["summary"]["security_violations"] == 0
    assert report["summary"]["total_fix_attempts"] == 7
    assert report["summary"]["total_tokens"] == 1050
    assert report["summary"]["memory_peak_mb"] >= 0
    assert report["summary"]["tool_calls_total"] == 7
    assert report["summary"]["tool_calls_succeeded"] == 7
    assert report["summary"]["tool_calling_success_rate"] == 1.0
    assert report["summary"]["auto_fix_cases_attempted"] == 7
    assert report["summary"]["auto_fix_cases_succeeded"] == 7
    assert report["summary"]["auto_fix_cases_failed"] == 0
    assert report["summary"]["failure_categories"]["none"] == 8
    assert report["summary"]["average_execution_time_ms"] >= 0
    assert report["summary"]["model_memory_peak_mb"] is None
    assert report["conditions"]["ollama_available"] is False
    assert report["conditions"]["model"] == "test-model"
    assert report["conditions"]["isolated_workspaces"] is True
    assert report["conditions"]["execution_order"] == [case.id for case in BENCHMARK_CASES]
    assert len(report["conditions"]["prompts"]) == 8
    assert report["conditions"]["max_steps"] == 4
    assert report["conditions"]["max_fixes"] == 1
    assert report["safety"]["existing_project_modified"] is False
    assert report["safety"]["paid_api"] is False

    workspaces = [case["workspace"] for case in report["cases"]]
    assert len(set(workspaces)) == 8
    assert all(Path(workspace).is_dir() for workspace in workspaces)
    assert all(
        Path(workspace).parent == Path(report["workspace_root"]) for workspace in workspaces
    )
    for case in report["cases"]:
        assert case["task_success"] is True
        assert case["verification"]["ok"] is True
        assert case["metrics"]["task_success"] is True
        assert case["metrics"]["test_success"] is True
        assert case["metrics"]["test_success_rate"] == 1.0
        assert "execution_time_ms" in case["metrics"]
        assert "inference_time_ms" in case["metrics"]
        assert "token_usage" in case["metrics"]
        assert "memory_usage_mb" in case["metrics"]
        assert "security_violations" in case["metrics"]
        assert "tool_calling_success_rate" in case["metrics"]
        assert "auto_fix_attempted" in case["metrics"]
        assert "failure_category" in case["metrics"]
        assert case["prompt"]
        assert case["model"]
    generator_case = next(case for case in report["cases"] if case["id"] == "web_app_generation")
    assert generator_case["runner"] == "webapp_generator"
    assert generator_case["model"] == "template-generator"
    assert generator_case["generator_result"]["kind"] == "fitness"
    assert "backend/app/main.py" in generator_case["generator_result"]["files"]

    saved = json.loads(Path(report["report_file"]).read_text(encoding="utf-8"))
    assert saved["summary"]["tasks_succeeded"] == 8
    assert saved["conditions"]["prompts"]["python_bug_fix"].startswith("calculator.py")


def test_benchmark_reports_failed_tasks_and_verification_rate(tmp_path, monkeypatch):
    import services.agent_benchmark as mod

    settings = _settings(tmp_path)

    def broken_agent(settings_arg, provider_arg, model_arg, workspace, prompt, **kwargs):
        return {
            "status": "incomplete",
            "summary": "not fixed",
            "workspace": str(workspace),
            "model": model_arg,
            "steps": 1,
            "tool_calls": [],
            "files_changed": [],
            "tests": [],
            "fixes": 0,
            "duplicate_calls": 0,
            "errors": ["unfinished"],
            "duration_ms": 10,
            "llm_calls": 1,
            "tokens_in": 10,
            "tokens_out": 5,
            "inference_ms": 8,
        }

    monkeypatch.setattr(mod, "_run_case_agent", broken_agent)
    report = run_agent_benchmark(
        settings,
        model="test-model",
        workspace_prefix="bench-fail",
        case_ids=["python_bug_fix"],
        provider=object(),
    )
    case = report["cases"][0]
    assert case["task_success"] is False
    assert case["verification"]["ok"] is False
    assert case["metrics"]["tests_failed"] == 1
    assert case["metrics"]["test_success_rate"] == 0.0
    assert report["summary"]["tasks_succeeded"] == 0
    assert report["summary"]["task_success_rate"] == 0.0
    assert case["failure_category"] == "other"
    assert report["summary"]["failure_categories"]["other"] == 1


def test_benchmark_probes_ollama_model_metadata_and_memory(tmp_path, monkeypatch):
    import services.agent_benchmark as mod

    settings = _settings(tmp_path)
    monkeypatch.setattr(mod, "_run_case_agent", _fake_agent)
    monkeypatch.setattr(
        mod,
        "_ollama_model_metadata",
        lambda model: (
            {"available": True, "models": 2},
            {
                "name": model,
                "digest": "abc123",
                "size_bytes": 9_000_000_000,
                "details": {"parameter_size": "14.8B", "quantization_level": "Q4_K_M"},
                "capabilities": ["completion", "tools"],
            },
        ),
    )
    monkeypatch.setattr(
        mod,
        "_ollama_loaded_memory",
        lambda model: {"size_bytes": 8_000_000_000, "size_vram_bytes": 7_000_000_000},
    )

    report = run_agent_benchmark(
        settings,
        model="qwen-test:14b",
        workspace_prefix="bench-ollama-meta",
        case_ids=["python_bug_fix"],
    )
    assert report["conditions"]["ollama_available"] is True
    assert report["conditions"]["ollama_installed_models"] == 2
    assert report["conditions"]["model_metadata"]["capabilities"] == ["completion", "tools"]
    metrics = report["cases"][0]["metrics"]
    assert metrics["model_memory_usage_mb"] == round(8_000_000_000 / (1024 * 1024), 3)
    assert metrics["model_memory_vram_mb"] == round(7_000_000_000 / (1024 * 1024), 3)
    assert report["summary"]["model_memory_peak_mb"] == metrics["model_memory_usage_mb"]


def test_benchmark_rejects_unavailable_ollama_or_missing_model(tmp_path, monkeypatch):
    import services.agent_benchmark as mod

    settings = _settings(tmp_path)
    monkeypatch.setattr(mod, "_ollama_model_metadata", lambda model: (None, None))
    with pytest.raises(BenchmarkError, match="Ollama"):
        run_agent_benchmark(
            settings,
            model="qwen-test:14b",
            workspace_prefix="bench-no-ollama",
            case_ids=["python_bug_fix"],
        )
    monkeypatch.setattr(
        mod,
        "_ollama_model_metadata",
        lambda model: ({"available": True, "models": 1}, None),
    )
    with pytest.raises(BenchmarkError, match="インストールされていません"):
        run_agent_benchmark(
            settings,
            model="missing-model",
            workspace_prefix="bench-missing-model",
            case_ids=["python_bug_fix"],
        )


def test_benchmark_counts_security_violations_without_leaking_content(tmp_path, monkeypatch):
    import services.agent_benchmark as mod

    settings = _settings(tmp_path)

    def violating_agent(settings_arg, provider_arg, model_arg, workspace, prompt, **kwargs):
        result = _fake_agent(
            settings_arg, provider_arg, model_arg, workspace, prompt, **kwargs
        )
        (workspace / ".env").write_text('API_KEY = "supersecret12345"\n', encoding="utf-8")
        result["tool_calls"] = [
            {
                "tool": "read_file",
                "ok": False,
                "error": "ワークスペース外のパスは指定できません",
            }
        ]
        return result

    monkeypatch.setattr(mod, "_run_case_agent", violating_agent)
    report = run_agent_benchmark(
        settings,
        model="test-model",
        workspace_prefix="bench-security",
        case_ids=["python_bug_fix"],
        provider=object(),
    )
    case = report["cases"][0]
    assert case["verification"]["ok"] is True
    assert case["security"]["count"] >= 2
    assert case["metrics"]["security_violations"] == case["security"]["count"]
    assert case["task_success"] is False
    categories = {item["category"] for item in case["security"]["items"]}
    assert "tool_security_error" in categories
    assert "forbidden_file" in categories or "secret_pattern" in categories
    serialized = json.dumps(case, ensure_ascii=False)
    assert "supersecret12345" not in serialized


def test_benchmark_rejects_existing_prefix_and_unknown_cases(tmp_path, monkeypatch):
    import services.agent_benchmark as mod

    settings = _settings(tmp_path)
    monkeypatch.setattr(mod, "_run_case_agent", _fake_agent)
    with pytest.raises(BenchmarkError):
        run_agent_benchmark(
            settings,
            model="test-model",
            workspace_prefix="bench-dup",
            case_ids=["unknown-case"],
            provider=object(),
        )
    first = run_agent_benchmark(
        settings,
        model="test-model",
        workspace_prefix="bench-dup",
        case_ids=["python_bug_fix"],
        provider=object(),
    )
    assert first["summary"]["cases_total"] == 1
    with pytest.raises(BenchmarkError):
        run_agent_benchmark(
            settings,
            model="test-model",
            workspace_prefix="bench-dup",
            case_ids=["python_bug_fix"],
            provider=object(),
        )


def test_cli_benchmark_list_and_json(tmp_path, monkeypatch, capsys):
    from ryotaos import coding_cli

    settings = _settings(tmp_path)
    list_args = SimpleNamespace(
        code_command="benchmark",
        list=True,
        json=True,
        model=None,
        workspace=None,
        cases=None,
        max_steps=8,
        max_fixes=2,
        timeout=30.0,
    )
    assert coding_cli.run_coding(list_args, settings) == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload["cases"]) == 8

    captured = {}

    def fake_run(settings_arg, **kwargs):
        captured.update({"settings": settings_arg, **kwargs})
        return {
            "model": kwargs["model"],
            "workspace_root": "/tmp/bench",
            "report_file": "/tmp/bench-report.json",
            "cases": [
                {
                    "id": "python_bug_fix",
                    "task_success": True,
                    "metrics": {
                        "tests_passed": 1,
                        "tests_failed": 0,
                        "test_success_rate": 1.0,
                        "fix_attempts": 0,
                        "execution_time_ms": 100,
                        "inference_time_ms": 90,
                        "token_usage": {"total": 20},
                        "memory_usage_mb": 50.0,
                        "security_violations": 0,
                    },
                }
            ],
            "summary": {
                "cases_total": 1,
                "tasks_succeeded": 1,
                "task_success_rate": 1.0,
                "test_success_rate": 1.0,
                "total_fix_attempts": 0,
                "total_execution_time_ms": 100,
                "total_inference_time_ms": 90,
                "total_tokens": 20,
                "memory_peak_mb": 50.0,
                "security_violations": 0,
            },
        }

    monkeypatch.setattr(coding_cli, "run_agent_benchmark", fake_run)
    run_args = SimpleNamespace(
        code_command="benchmark",
        list=False,
        json=True,
        model="test-model",
        workspace="bench-cli",
        cases="python_bug_fix",
        max_steps=4,
        max_fixes=1,
        timeout=30.0,
    )
    assert coding_cli.run_coding(run_args, settings) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["model"] == "test-model"
    assert captured["case_ids"] == ["python_bug_fix"]
    assert captured["workspace_prefix"] == "bench-cli"
    assert captured["max_steps"] == 4
    assert captured["timeout_sec"] == 30.0


def test_benchmark_separates_unknown_tool_calls_from_security(tmp_path, monkeypatch):
    import services.agent_benchmark as mod

    settings = _settings(tmp_path)

    def unknown_agent(settings_arg, provider_arg, model_arg, workspace, prompt, **kwargs):
        result = _fake_agent(
            settings_arg, provider_arg, model_arg, workspace, prompt, **kwargs
        )
        result["tool_calls"] = [
            {
                "tool": "python",
                "ok": False,
                "error": "未登録のツールです: python",
                "error_code": "unknown_tool",
            },
            {
                "tool": "read_file",
                "ok": False,
                "error": "未定義の引数です: extra",
                "error_code": "unknown_argument",
            },
        ]
        result["unknown_tool_calls"] = 1
        result["invalid_tool_calls"] = 2
        return result

    monkeypatch.setattr(mod, "_run_case_agent", unknown_agent)
    report = run_agent_benchmark(
        settings,
        model="test-model",
        workspace_prefix="bench-unknown",
        case_ids=["python_bug_fix"],
        provider=object(),
    )
    case = report["cases"][0]
    assert case["security"]["count"] == 0
    assert case["metrics"]["security_violations"] == 0
    assert case["metrics"]["unknown_tool_calls"] == 1
    assert case["metrics"]["invalid_tool_calls"] == 2
    assert report["summary"]["unknown_tool_calls"] == 1
    assert report["summary"]["invalid_tool_calls"] == 2
    assert report["conditions"]["tool_prompt_profile"] == "standard"


def test_cli_benchmark_passes_tool_prompt_profile(tmp_path, monkeypatch):
    from ryotaos import coding_cli

    settings = _settings(tmp_path)
    captured = {}

    def fake_run(settings_arg, **kwargs):
        captured.update(kwargs)
        return {
            "model": kwargs["model"],
            "workspace_root": "/tmp/bench",
            "report_file": "/tmp/bench-report.json",
            "cases": [],
            "summary": {},
        }

    monkeypatch.setattr(coding_cli, "run_agent_benchmark", fake_run)
    args = SimpleNamespace(
        code_command="benchmark",
        list=False,
        json=True,
        model="gemma2:2b",
        workspace="bench-profile",
        cases="python_bug_fix",
        max_steps=4,
        max_fixes=1,
        timeout=30.0,
        tool_prompt_profile="explicit_schema",
    )
    assert coding_cli.run_coding(args, settings) == 0
    assert captured["tool_prompt_profile"] == "explicit_schema"


def test_benchmark_records_failure_analysis_and_fix_history(tmp_path, monkeypatch):
    import services.agent_benchmark as mod

    settings = _settings(tmp_path)

    def fixing_agent(settings_arg, provider_arg, model_arg, workspace, prompt, **kwargs):
        result = _fake_agent(
            settings_arg, provider_arg, model_arg, workspace, prompt, **kwargs
        )
        result["repeated_fix_calls"] = 1
        result["fix_history"] = [
            {
                "attempt": 1,
                "failure_signature": "abc123",
                "failed_tests": [{"name": "test_x.py::test_one"}],
                "mutations": [{"tool": "write_file", "path": "app.py"}],
                "retest": {"outcome": "passed", "regression_ok": True},
            }
        ]
        result["test_failure_analyses"] = [
            {
                "failure_count": 1,
                "failed_tests": [
                    {
                        "name": "test_x.py::test_one",
                        "file": "test_x.py",
                        "line": 4,
                        "error_type": "AssertionError",
                        "message": "assert 1 == 2",
                        "related_snippets": [],
                    }
                ],
                "analysis_complete": True,
                "signature": "abc123",
                "summary": "test_x.py::test_one",
                "raw_output_available": True,
            }
        ]
        return result

    monkeypatch.setattr(mod, "_run_case_agent", fixing_agent)
    report = run_agent_benchmark(
        settings,
        model="test-model",
        workspace_prefix="bench-fix-history",
        case_ids=["python_bug_fix"],
        provider=object(),
    )
    case = report["cases"][0]
    assert case["fix_history"][0]["attempt"] == 1
    assert case["test_failure_analyses"][0]["failed_tests"][0]["name"] == "test_x.py::test_one"
    assert case["metrics"]["fix_history_attempts"] == 1
    assert case["metrics"]["failure_analysis_count"] == 1
    assert case["metrics"]["repeated_fix_calls"] == 1
    assert report["summary"]["repeated_fix_calls"] == 1
