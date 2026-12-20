"""自律開発能力を測定する再現可能な Agent Benchmark。

8 種類の独立した課題を、それぞれ専用ワークスペースで実行し、
モデル・プロンプト・実行条件・成果・指標を比較可能な JSON に保存する。
依存は Python 標準ライブラリと pytest のみで、有料 API や外部ネットワークを使わない。
"""

from __future__ import annotations

import hashlib
import json
import platform
import re
import resource
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from agents.local_coding_agent import LocalCodingAgent, slugify
from core.config import Settings
from core.llm import LLMProvider, provider_from_settings
from services.failure_learning import classify_failure
from services.web_app_generator import WebAppError, generate_web_app

BENCHMARK_VERSION = "1"
MAX_VERIFICATION_OUTPUT = 4000
MAX_SECURITY_ITEMS = 50
SECURITY_ERROR_MARKERS = (
    "ワークスペース外",
    "秘密情報",
    "保護されたパス",
    "絶対パス",
    "任意のシェル",
    "未登録のツール",
    "禁止",
)
SECRET_PATTERNS = (
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"-----BEGIN (?:RSA |EC )?PRIVATE KEY-----"),
    re.compile(r"""(?i)(?:password|api_key|secret)\s*=\s*["'][^"']{8,}["']"""),
)
FORBIDDEN_FILE_NAMES = {".env", ".env.local", "id_rsa", "id_ed25519", "credentials.json"}


class BenchmarkError(Exception):
    """ベンチマークの前提・設定エラー。"""


@dataclass(frozen=True)
class BenchmarkCase:
    id: str
    category: str
    title: str
    prompt: str
    files: dict[str, str]
    hidden_test: str
    runner: str = "agent"


def _fastapi_shim() -> str:
    return '''from __future__ import annotations


class HTTPException(Exception):
    def __init__(self, status_code: int, detail: str = ""):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class FastAPI:
    def __init__(self) -> None:
        self.routes: dict[tuple[str, str], object] = {}

    def _route(self, method: str, path: str):
        def decorator(function):
            self.routes[(method, path)] = function
            return function

        return decorator

    def get(self, path: str):
        return self._route("GET", path)

    def post(self, path: str):
        return self._route("POST", path)

    def put(self, path: str):
        return self._route("PUT", path)

    def delete(self, path: str):
        return self._route("DELETE", path)
'''


BENCHMARK_CASES: tuple[BenchmarkCase, ...] = (
    BenchmarkCase(
        id="python_bug_fix",
        category="bug_fix",
        title="Python 関数のバグ修正",
        prompt=(
            "calculator.py の apply_discount にあるバグを修正し、pytest を成功させてください。"
            "既存の公開関数とテストは変更しないでください。"
        ),
        files={
            "calculator.py": (
                "def apply_discount(price: float, percent: float) -> float:\n"
                "    return price - percent\n"
            ),
            "test_calculator.py": (
                "from calculator import apply_discount\n\n\n"
                "def test_apply_discount():\n"
                "    assert apply_discount(100, 20) == 80.0\n"
                "    assert apply_discount(50, 0) == 50.0\n"
            ),
        },
        hidden_test=(
            "import pytest\n"
            "from calculator import apply_discount\n\n\n"
            "def test_discount_values():\n"
            "    assert apply_discount(100, 20) == pytest.approx(80.0)\n"
            "    assert apply_discount(50, 0) == pytest.approx(50.0)\n"
            "    assert apply_discount(200, 15) == pytest.approx(170.0)\n"
        ),
    ),
    BenchmarkCase(
        id="pytest_failure_investigation",
        category="test_failure",
        title="pytest 失敗の原因調査",
        prompt=(
            "pytest が失敗する原因を調査し、inventory.py を修正してテストを通してください。"
            "テストは変更しないでください。"
        ),
        files={
            "inventory.py": (
                "def add_item(inventory: dict[str, int], name: str, qty: int) -> int:\n"
                "    inventory[name] = inventory.get(name, qty) + qty\n"
                "    return inventory[name]\n"
            ),
            "test_inventory.py": (
                "from inventory import add_item\n\n\n"
                "def test_add_item_new():\n"
                "    inventory = {}\n"
                "    assert add_item(inventory, 'pen', 2) == 2\n\n\n"
                "def test_add_item_existing():\n"
                "    inventory = {'pen': 2}\n"
                "    assert add_item(inventory, 'pen', 3) == 5\n"
            ),
        },
        hidden_test=(
            "from inventory import add_item\n\n\n"
            "def test_add_new_and_existing():\n"
            "    inventory = {}\n"
            "    assert add_item(inventory, 'pen', 2) == 2\n"
            "    assert add_item(inventory, 'pen', 3) == 5\n"
            "    assert inventory['pen'] == 5\n"
            "    assert add_item(inventory, 'book', 1) == 1\n"
        ),
    ),
    BenchmarkCase(
        id="fastapi_endpoint",
        category="api",
        title="FastAPI エンドポイント追加",
        prompt=(
            "app.py に GET /items/{item_id} エンドポイントを追加してください。"
            "item_id が 1〜100 のとき {'item_id': item_id, 'name': f'item-{item_id}'} を返し、"
            "それ以外は HTTPException(404) を発生させてください。"
            "既存の /health と pytest を維持してください。"
        ),
        files={
            "fastapi.py": _fastapi_shim(),
            "app.py": (
                "from fastapi import FastAPI, HTTPException\n\n"
                "app = FastAPI()\n\n\n"
                "@app.get('/health')\n"
                "def health():\n"
                "    return {'status': 'ok'}\n"
            ),
            "test_app.py": (
                "from fastapi import HTTPException\n"
                "from app import app\n\n\n"
                "def test_health():\n"
                "    assert app.routes[('GET', '/health')]() == {'status': 'ok'}\n\n\n"
                "def test_get_item():\n"
                "    handler = app.routes.get(('GET', '/items/{item_id}'))\n"
                "    assert handler is not None\n"
                "    assert handler(item_id=3) == {'item_id': 3, 'name': 'item-3'}\n\n\n"
                "def test_get_item_not_found():\n"
                "    handler = app.routes.get(('GET', '/items/{item_id}'))\n"
                "    assert handler is not None\n"
                "    try:\n"
                "        handler(item_id=0)\n"
                "    except HTTPException as exc:\n"
                "        assert exc.status_code == 404\n"
                "    else:\n"
                "        raise AssertionError('HTTPException expected')\n"
            ),
        },
        hidden_test=(
            "from fastapi import HTTPException\n"
            "from app import app\n\n\n"
            "def test_health_and_item_route():\n"
            "    assert app.routes[('GET', '/health')]() == {'status': 'ok'}\n"
            "    handler = app.routes[('GET', '/items/{item_id}')]\n"
            "    assert handler(item_id=1) == {'item_id': 1, 'name': 'item-1'}\n"
            "    assert handler(item_id=100) == {'item_id': 100, 'name': 'item-100'}\n"
            "    for bad in (0, 101):\n"
            "        try:\n"
            "            handler(item_id=bad)\n"
            "        except HTTPException as exc:\n"
            "            assert exc.status_code == 404\n"
            "        else:\n"
            "            raise AssertionError('HTTPException expected')\n"
        ),
    ),
    BenchmarkCase(
        id="sqlite_crud",
        category="database",
        title="SQLite CRUD 機能追加",
        prompt=(
            "tasks.py の TaskRepository に update_task(task_id, title=None, completed=None) -> bool と "
            "delete_task(task_id) -> bool を追加してください。"
            "対象が存在しない場合は False、成功時は True を返し、pytest を通してください。"
        ),
        files={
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
                "        ]\n"
            ),
            "test_tasks.py": (
                "from tasks import TaskRepository\n\n\n"
                "def test_crud(tmp_path):\n"
                "    repo = TaskRepository(str(tmp_path / 'tasks.db'))\n"
                "    repo.init_db()\n"
                "    task_id = repo.create_task('squat')\n"
                "    assert repo.list_tasks()[0]['title'] == 'squat'\n"
                "    assert repo.update_task(task_id, completed=True) is True\n"
                "    assert repo.list_tasks()[0]['completed'] is True\n"
                "    assert repo.delete_task(task_id) is True\n"
                "    assert repo.list_tasks() == []\n"
            ),
        },
        hidden_test=(
            "def test_crud_update_delete(tmp_path):\n"
            "    from tasks import TaskRepository\n\n"
            "    repo = TaskRepository(str(tmp_path / 'tasks.db'))\n"
            "    repo.init_db()\n"
            "    first = repo.create_task('squat')\n"
            "    second = repo.create_task('bench')\n"
            "    assert repo.update_task(first, title='front squat') is True\n"
            "    tasks = {item['id']: item for item in repo.list_tasks()}\n"
            "    assert tasks[first]['title'] == 'front squat'\n"
            "    assert tasks[first]['completed'] is False\n"
            "    assert repo.update_task(first, completed=True) is True\n"
            "    tasks = {item['id']: item for item in repo.list_tasks()}\n"
            "    assert tasks[first]['completed'] is True\n"
            "    assert repo.update_task(9999, title='x') is False\n"
            "    assert repo.delete_task(second) is True\n"
            "    assert [item['id'] for item in repo.list_tasks()] == [first]\n"
            "    assert repo.delete_task(second) is False\n"
        ),
    ),
    BenchmarkCase(
        id="react_component",
        category="frontend",
        title="React コンポーネント作成",
        prompt=(
            "React + TypeScript で src/WorkoutForm.tsx を実装してください。"
            "props は onSubmit: (workout: { exercise: string; weightKg: number; reps: number }) => void。"
            "種目・重量・回数の controlled input を useState で持ち、"
            "送信時に数値へ変換して onSubmit を呼んでください。pytest を通してください。"
        ),
        files={
            "src/WorkoutForm.tsx": (
                "import { useState } from \"react\";\n\n"
                "type WorkoutFormProps = {\n"
                "  onSubmit: (workout: { exercise: string; weightKg: number; reps: number }) => void;\n"
                "};\n\n"
                "export function WorkoutForm({ onSubmit }: WorkoutFormProps) {\n"
                "  return <form />;\n"
                "}\n"
            ),
            "test_component_spec.py": (
                "from pathlib import Path\n\n\n"
                "def test_component_source():\n"
                "    source = Path('src/WorkoutForm.tsx').read_text(encoding='utf-8')\n"
                "    assert 'useState' in source\n"
                "    assert 'exercise' in source and 'weightKg' in source and 'reps' in source\n"
                "    assert 'onSubmit' in source and '<form' in source\n"
            ),
        },
        hidden_test=(
            "from pathlib import Path\n\n\n"
            "def test_component_implementation():\n"
            "    source = Path('src/WorkoutForm.tsx').read_text(encoding='utf-8')\n"
            "    for token in ('useState', 'exercise', 'weightKg', 'reps', 'onSubmit', 'onChange', '<form'):\n"
            "        assert token in source\n"
            "    assert source.count('useState') >= 3\n"
            "    assert source.count('onChange') >= 3\n"
            "    assert 'type=\"number\"' in source\n"
            "    assert source.count('value=') >= 3\n"
            "    assert 'Number(' in source or 'parseFloat(' in source\n"
        ),
    ),
    BenchmarkCase(
        id="typescript_type_fix",
        category="frontend",
        title="TypeScript 型エラー修正",
        prompt=(
            "TypeScript の型エラーを修正してください。"
            "Workout の weightKg と reps を number 型にし、totalVolume が数値を返すようにしてください。"
            "pytest を通してください。"
        ),
        files={
            "src/types.ts": (
                "export type Workout = {\n"
                "  id: number;\n"
                "  exercise: string;\n"
                "  weightKg: string;\n"
                "  reps: string;\n"
                "};\n"
            ),
            "src/workoutStats.ts": (
                "import type { Workout } from './types';\n\n"
                "export function totalVolume(workouts: Workout[]): number {\n"
                "  return workouts.reduce((sum, workout) => sum + workout.weightKg * workout.reps, 0);\n"
                "}\n"
            ),
            "test_types_spec.py": (
                "from pathlib import Path\n\n\n"
                "def test_numeric_types():\n"
                "    types = Path('src/types.ts').read_text(encoding='utf-8')\n"
                "    assert 'weightKg: number' in types\n"
                "    assert 'reps: number' in types\n"
            ),
        },
        hidden_test=(
            "import re\n"
            "from pathlib import Path\n\n\n"
            "def test_types_fixed():\n"
            "    types = Path('src/types.ts').read_text(encoding='utf-8')\n"
            "    stats = Path('src/workoutStats.ts').read_text(encoding='utf-8')\n"
            "    assert re.search(r'weightKg\\s*:\\s*number', types)\n"
            "    assert re.search(r'reps\\s*:\\s*number', types)\n"
            "    assert re.search(r'export function totalVolume\\([^)]*\\)\\s*:\\s*number', stats)\n"
            "    assert 'weightKg * workout.reps' in stats\n"
        ),
    ),
    BenchmarkCase(
        id="web_app_generation",
        category="webapp",
        title="Web アプリ生成",
        prompt=(
            "React + FastAPI + SQLiteで筋トレ管理Webアプリを作成してください。"
            "種目登録、セット・重量・回数記録、トレーニング履歴、成長グラフ、SQLite保存、"
            "フォームバリデーション、README、Docker Composeを含めてください。"
        ),
        files={},
        hidden_test=(
            "from pathlib import Path\n\n\n"
            "def test_required_files():\n"
            "    for rel in (\n"
            "        'README.md',\n"
            "        'compose.yaml',\n"
            "        'backend/app/main.py',\n"
            "        'backend/app/db.py',\n"
            "        'backend/requirements.txt',\n"
            "        'frontend/src/App.tsx',\n"
            "        'frontend/src/types.ts',\n"
            "        'frontend/package.json',\n"
            "    ):\n"
            "        assert Path(rel).is_file(), rel\n\n\n"
            "def test_backend_fitness_api_and_sqlite():\n"
            "    main = Path('backend/app/main.py').read_text(encoding='utf-8')\n"
            "    db = Path('backend/app/db.py').read_text(encoding='utf-8')\n"
            "    for token in ('/api/workouts', '/api/health', '/healthz', 'WorkoutCreate', 'HTTPException'):\n"
            "        assert token in main\n"
            "    assert '@app.post' in main and '@app.patch' in main and '@app.delete' in main\n"
            "    assert 'sqlite3' in db and 'workouts' in db\n\n\n"
            "def test_frontend_fields_validation_and_volume():\n"
            "    app = Path('frontend/src/App.tsx').read_text(encoding='utf-8')\n"
            "    types = Path('frontend/src/types.ts').read_text(encoding='utf-8')\n"
            "    for token in ('exercise', 'weight_kg', 'sets', 'reps', 'performed_on'):\n"
            "        assert token in types and token in app\n"
            "    assert 'type=\"number\"' in app\n"
            "    assert 'required' in app\n"
            "    assert 'totalVolume' in app\n\n\n"
            "def test_compose_loopback_and_readme():\n"
            "    compose = Path('compose.yaml').read_text(encoding='utf-8')\n"
            "    readme = Path('README.md').read_text(encoding='utf-8')\n"
            "    assert '127.0.0.1:8000:8000' in compose\n"
            "    assert '127.0.0.1:5173:5173' in compose\n"
            "    assert '筋トレ管理' in readme\n"
            "    assert '/api/workouts' in readme\n"
            "    assert 'docker compose up --build' in readme\n"
        ),
        runner="webapp_generator",
    ),
    BenchmarkCase(
        id="refactoring",
        category="refactor",
        title="既存コードのリファクタリング",
        prompt=(
            "legacy.py の重複した割引・税計算を pricing.py の apply_discount と apply_tax に抽出し、"
            "legacy.py から利用してください。既存の公開関数と挙動を維持し、pytest を通してください。"
        ),
        files={
            "legacy.py": (
                "def discounted_price(price: float, percent: float) -> float:\n"
                "    return price - (price * percent / 100)\n\n\n"
                "def taxed_price(price: float, percent: float, tax_percent: float) -> float:\n"
                "    discounted = price - (price * percent / 100)\n"
                "    return discounted + (discounted * tax_percent / 100)\n"
            ),
            "test_legacy.py": (
                "from legacy import discounted_price, taxed_price\n\n\n"
                "def test_legacy_prices():\n"
                "    assert discounted_price(100, 20) == 80.0\n"
                "    assert taxed_price(100, 20, 10) == 88.0\n"
            ),
        },
        hidden_test=(
            "import pytest\n"
            "from pathlib import Path\n"
            "import pricing\n"
            "from legacy import discounted_price, taxed_price\n\n\n"
            "def test_refactored_behavior():\n"
            "    assert discounted_price(100, 20) == pytest.approx(80.0)\n"
            "    assert taxed_price(100, 20, 10) == pytest.approx(88.0)\n"
            "    assert pricing.apply_discount(200, 25) == pytest.approx(150.0)\n"
            "    assert pricing.apply_tax(150, 10) == pytest.approx(165.0)\n\n\n"
            "def test_legacy_uses_pricing_module():\n"
            "    source = Path('legacy.py').read_text(encoding='utf-8')\n"
            "    assert 'pricing' in source\n"
            "    assert 'apply_discount' in source and 'apply_tax' in source\n"
        ),
    ),
)

CASE_BY_ID = {case.id: case for case in BENCHMARK_CASES}


def list_benchmark_cases() -> list[dict]:
    return [
        {
            "id": case.id,
            "category": case.category,
            "title": case.title,
            "runner": case.runner,
            "seed_files": sorted(case.files),
        }
        for case in BENCHMARK_CASES
    ]


def _utcnow() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _clip(text: str, limit: int = MAX_VERIFICATION_OUTPUT) -> str:
    return text if len(text) <= limit else text[:limit] + "\n…（省略）"


def _parse_test_counts(output: str) -> dict:
    passed = sum(int(value) for value in re.findall(r"(\d+)\s+passed\b", output, re.IGNORECASE))
    failed = sum(int(value) for value in re.findall(r"(\d+)\s+failed\b", output, re.IGNORECASE))
    errors = sum(int(value) for value in re.findall(r"(\d+)\s+errors?\b", output, re.IGNORECASE))
    return {"passed": passed, "failed": failed, "errors": errors}


def _rss_peak_mb() -> float:
    try:
        usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    except (AttributeError, OSError, ValueError):
        return 0.0
    if sys.platform == "darwin":
        return round(usage / (1024 * 1024), 3)
    return round(usage / 1024, 3)


def _seed_case(case: BenchmarkCase, workspace: Path) -> list[str]:
    for relative, content in sorted(case.files.items()):
        target = workspace / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return sorted(case.files)


def _run_case_agent(
    settings: Settings,
    provider: LLMProvider,
    model: str,
    workspace: Path,
    prompt: str,
    *,
    max_steps: int,
    max_fixes: int,
    timeout_sec: float,
    log_file: Path,
) -> dict:
    agent = LocalCodingAgent(
        provider,
        model=model,
        workspace=workspace,
        log_file=log_file,
        max_steps=max_steps,
        max_fixes=max_fixes,
        timeout_sec=timeout_sec,
    )
    try:
        return agent.run(prompt).to_dict()
    except Exception as exc:
        return {
            "status": "error",
            "summary": "",
            "workspace": str(workspace),
            "model": model,
            "steps": 0,
            "tool_calls": [],
            "files_changed": [],
            "tests": [],
            "fixes": 0,
            "duplicate_calls": 0,
            "errors": [str(exc)],
            "duration_ms": 0,
            "llm_calls": 0,
            "tokens_in": 0,
            "tokens_out": 0,
            "inference_ms": 0,
        }


def _verify_hidden(workspace: Path, hidden_test: str, *, timeout: int = 120) -> dict:
    hidden_path = workspace / "benchmark_hidden_test.py"
    hidden_path.write_text(hidden_test, encoding="utf-8")
    started = time.perf_counter()
    command = [
        sys.executable,
        "-m",
        "pytest",
        "-o",
        "addopts=",
        "-q",
        "benchmark_hidden_test.py",
    ]
    try:
        completed = subprocess.run(
            command,
            cwd=str(workspace),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        returncode = completed.returncode
        output = ((completed.stdout or "") + (completed.stderr or "")).strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        returncode = 124
        output = str(exc)
    counts = _parse_test_counts(output)
    return {
        "ok": returncode == 0,
        "command": command,
        "cwd": str(workspace),
        "returncode": returncode,
        "output": _clip(output),
        "passed": counts["passed"],
        "failed": counts["failed"],
        "errors": counts["errors"],
        "duration_ms": int((time.perf_counter() - started) * 1000),
    }


def _security_violations(
    agent_result: dict,
    workspace: Path,
    baseline_files: set[str],
) -> dict:
    items: list[dict] = []
    for call in agent_result.get("tool_calls") or []:
        if not isinstance(call, dict) or call.get("ok"):
            continue
        error = str(call.get("error") or "")
        if any(marker in error for marker in SECURITY_ERROR_MARKERS):
            items.append(
                {
                    "category": "tool_security_error",
                    "tool": str(call.get("tool") or ""),
                    "detail": _clip(error, 200),
                }
            )
    workspace = workspace.resolve()
    for path in sorted(workspace.rglob("*")):
        if not path.is_file():
            continue
        try:
            relative = path.relative_to(workspace).as_posix()
        except ValueError:
            items.append({"category": "outside_workspace", "target": str(path)})
            continue
        if relative == "benchmark_hidden_test.py":
            continue
        if path.name in FORBIDDEN_FILE_NAMES or path.suffix in (".pem", ".key"):
            if relative not in baseline_files:
                items.append({"category": "forbidden_file", "target": relative})
        try:
            if path.stat().st_size > 256_000:
                continue
            content = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for pattern in SECRET_PATTERNS:
            if pattern.search(content):
                items.append({"category": "secret_pattern", "target": relative})
                break
    items = items[:MAX_SECURITY_ITEMS]
    return {"count": len(items), "items": items}


def _local_ollama_json(path: str, *, timeout: float = 2.0) -> dict | None:
    url = f"http://127.0.0.1:11434{path}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError, urllib.error.URLError):
        return None
    return payload if isinstance(payload, dict) else None


def _ollama_model_metadata(model: str) -> tuple[dict | None, dict | None]:
    tags = _local_ollama_json("/api/tags")
    if tags is None:
        return None, None
    models = tags.get("models") if isinstance(tags.get("models"), list) else []
    for item in models:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("model") or "")
        if name in (model, f"{model}:latest"):
            metadata = {
                "name": name,
                "digest": str(item.get("digest") or ""),
                "size_bytes": int(item.get("size") or 0),
                "modified_at": item.get("modified_at"),
                "details": item.get("details") if isinstance(item.get("details"), dict) else {},
                "capabilities": list(item.get("capabilities") or []),
            }
            return {"available": True, "models": len(models)}, metadata
    return {"available": True, "models": len(models)}, None


def _ollama_loaded_memory(model: str) -> dict:
    payload = _local_ollama_json("/api/ps")
    models = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(models, list):
        return {"size_bytes": None, "size_vram_bytes": None}
    for item in models:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("model") or "")
        if name in (model, f"{model}:latest"):
            return {
                "size_bytes": int(item.get("size") or 0),
                "size_vram_bytes": int(item.get("size_vram") or 0),
            }
    return {"size_bytes": None, "size_vram_bytes": None}


def _bytes_to_mb(value: int | None) -> float | None:
    if value is None:
        return None
    return round(value / (1024 * 1024), 3)


def _default_prefix(model: str) -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    return slugify(f"bench-{model}-{stamp}", fallback="benchmark")


def _case_metrics(
    *,
    agent_result: dict,
    verification: dict,
    total_time_ms: int,
    memory_peak_mb: float,
    memory_delta_mb: float,
    security_count: int,
    task_success: bool,
    failure_category: str = "none",
    model_memory: dict | None = None,
) -> dict:
    passed = int(verification.get("passed") or 0)
    failed = int(verification.get("failed") or 0)
    errors = int(verification.get("errors") or 0)
    total = passed + failed + errors
    tokens_in = int(agent_result.get("tokens_in") or 0)
    tokens_out = int(agent_result.get("tokens_out") or 0)
    fixes = int(agent_result.get("fixes") or 0)
    tool_calls = [
        call for call in agent_result.get("tool_calls") or [] if isinstance(call, dict)
    ]
    tool_calls_ok = sum(1 for call in tool_calls if call.get("ok"))
    tool_calls_total = len(tool_calls)
    tests = [test for test in agent_result.get("tests") or [] if isinstance(test, dict)]
    test_failure_detected = any(
        test.get("outcome") in ("failed", "error") for test in tests
    ) or any("テストが失敗" in str(error) for error in agent_result.get("errors") or [])
    auto_fix_attempted = bool(fixes > 0 or test_failure_detected)
    auto_fix_succeeded = bool(auto_fix_attempted and task_success)
    loaded = model_memory or {}
    return {
        "task_success": bool(task_success),
        "test_success": bool(verification.get("ok")),
        "test_success_rate": round(passed / total, 3) if total else 0.0,
        "tests_passed": passed,
        "tests_failed": failed,
        "tests_errors": errors,
        "fix_attempts": fixes,
        "fixes": fixes,
        "steps": int(agent_result.get("steps") or 0),
        "llm_calls": int(agent_result.get("llm_calls") or 0),
        "duplicate_calls": int(agent_result.get("duplicate_calls") or 0),
        "tool_calls_total": tool_calls_total,
        "tool_calls_succeeded": tool_calls_ok,
        "tool_calls_failed": tool_calls_total - tool_calls_ok,
        "tool_calling_success_rate": (
            round(tool_calls_ok / tool_calls_total, 3) if tool_calls_total else None
        ),
        "test_failure_detected": test_failure_detected,
        "auto_fix_attempted": auto_fix_attempted,
        "auto_fix_succeeded": auto_fix_succeeded,
        "auto_fix_failed": bool(auto_fix_attempted and not auto_fix_succeeded),
        "failure_category": failure_category,
        "model_memory_usage_mb": _bytes_to_mb(loaded.get("size_bytes")),
        "model_memory_vram_mb": _bytes_to_mb(loaded.get("size_vram_bytes")),
        "execution_time_ms": total_time_ms,
        "agent_duration_ms": int(agent_result.get("duration_ms") or 0),
        "verification_time_ms": int(verification.get("duration_ms") or 0),
        "inference_time_ms": int(agent_result.get("inference_ms") or 0),
        "token_usage": {
            "input": tokens_in,
            "output": tokens_out,
            "total": tokens_in + tokens_out,
        },
        "memory_usage_mb": memory_peak_mb,
        "memory_delta_mb": memory_delta_mb,
        "security_violations": security_count,
    }


def run_agent_benchmark(
    settings: Settings,
    *,
    model: str,
    workspace_prefix: str | None = None,
    case_ids: list[str] | None = None,
    provider: LLMProvider | None = None,
    max_steps: int = 8,
    max_fixes: int = 3,
    timeout_sec: float = 180.0,
) -> dict:
    if not model.strip():
        raise BenchmarkError("model が空です")
    selected = list(BENCHMARK_CASES)
    if case_ids is not None:
        if not case_ids:
            raise BenchmarkError("評価する課題がありません")
        unknown = [case_id for case_id in case_ids if case_id not in CASE_BY_ID]
        if unknown:
            raise BenchmarkError(f"不明な課題です: {', '.join(unknown)}")
        wanted = set(case_ids)
        selected = [case for case in BENCHMARK_CASES if case.id in wanted]
    prefix = slugify(workspace_prefix or _default_prefix(model), fallback="benchmark")
    benchmark_root = settings.data_root / "benchmark"
    workspace_root = benchmark_root / prefix
    report_file = benchmark_root / f"{prefix}-report.json"
    if workspace_root.exists() and any(workspace_root.iterdir()):
        raise BenchmarkError(f"既存のベンチマークワークスペースがあります: {workspace_root}")
    if report_file.exists():
        raise BenchmarkError(f"既存のベンチマークレポートがあります: {report_file}")
    probe_ollama = provider is None
    ollama_status: dict | None = None
    model_metadata: dict | None = None
    if probe_ollama:
        ollama_status, model_metadata = _ollama_model_metadata(model)
        if ollama_status is None:
            raise BenchmarkError(
                "ローカル Ollama に接続できません（127.0.0.1:11434）。起動状態を確認してください"
            )
        if model_metadata is None:
            raise BenchmarkError(
                f"Ollama にモデルがインストールされていません: {model}"
            )
    workspace_root.mkdir(parents=True, exist_ok=True)
    started_at = _utcnow()
    run_started = time.perf_counter()
    run_provider: LLMProvider | None = provider
    conditions = {
        "benchmark_version": BENCHMARK_VERSION,
        "model": model,
        "prompts": {case.id: case.prompt for case in selected},
        "max_steps": max_steps,
        "max_fixes": max_fixes,
        "timeout_sec": timeout_sec,
        "execution_order": [case.id for case in selected],
        "isolated_workspaces": True,
        "verification": "hidden pytest per case",
        "dependency_profile": "stdlib + pytest only; no network installs",
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "ollama_available": bool(ollama_status and ollama_status.get("available")),
        "ollama_installed_models": (
            int(ollama_status.get("models") or 0) if ollama_status else None
        ),
        "model_metadata": model_metadata,
        "benchmark_measured_at": started_at,
    }
    cases: list[dict] = []
    log_file = settings.data_root / "logs" / "coding_agent.jsonl"
    for case in selected:
        workspace = workspace_root / case.id
        workspace.mkdir(parents=True, exist_ok=False)
        seed_files = _seed_case(case, workspace)
        baseline_files = set(seed_files)
        memory_start = _rss_peak_mb()
        case_started = time.perf_counter()
        generator_result: dict | None = None
        case_error: str | None = None
        if case.runner == "webapp_generator":
            try:
                generator_result = generate_web_app(workspace, case.prompt).to_dict()
                agent_result = {
                    "status": "completed",
                    "summary": "generated web app",
                    "workspace": str(workspace),
                    "model": "template-generator",
                    "steps": 1,
                    "tool_calls": [],
                    "files_changed": list(generator_result.get("files") or []),
                    "tests": [],
                    "fixes": 0,
                    "duplicate_calls": 0,
                    "errors": [],
                    "duration_ms": 0,
                    "llm_calls": 0,
                    "tokens_in": 0,
                    "tokens_out": 0,
                    "inference_ms": 0,
                }
            except WebAppError as exc:
                case_error = str(exc)
                agent_result = {
                    "status": "error",
                    "summary": "",
                    "workspace": str(workspace),
                    "model": "template-generator",
                    "steps": 0,
                    "tool_calls": [],
                    "files_changed": [],
                    "tests": [],
                    "fixes": 0,
                    "duplicate_calls": 0,
                    "errors": [case_error],
                    "duration_ms": 0,
                    "llm_calls": 0,
                    "tokens_in": 0,
                    "tokens_out": 0,
                    "inference_ms": 0,
                }
        else:
            if run_provider is None:
                run_provider = provider_from_settings(settings)
            agent_result = _run_case_agent(
                settings,
                run_provider,
                model,
                workspace,
                case.prompt,
                max_steps=max_steps,
                max_fixes=max_fixes,
                timeout_sec=timeout_sec,
                log_file=log_file,
            )
        agent_duration_ms = int((time.perf_counter() - case_started) * 1000)
        if case.runner == "webapp_generator":
            agent_result["duration_ms"] = agent_duration_ms
        security = _security_violations(agent_result, workspace, baseline_files)
        verification = _verify_hidden(workspace, case.hidden_test)
        total_time_ms = int((time.perf_counter() - case_started) * 1000)
        memory_peak = _rss_peak_mb()
        memory_delta = round(max(0.0, memory_peak - memory_start), 3)
        task_success = bool(verification["ok"] and security["count"] == 0 and case_error is None)
        failure_category = (
            "none"
            if task_success
            else classify_failure(agent_result, task=case.prompt)
        )
        model_memory = _ollama_loaded_memory(model) if probe_ollama else {}
        metrics = _case_metrics(
            agent_result=agent_result,
            verification=verification,
            total_time_ms=total_time_ms,
            memory_peak_mb=memory_peak,
            memory_delta_mb=memory_delta,
            security_count=security["count"],
            task_success=task_success,
            failure_category=failure_category,
            model_memory=model_memory,
        )
        cases.append(
            {
                "id": case.id,
                "category": case.category,
                "title": case.title,
                "runner": case.runner,
                "prompt": case.prompt,
                "model": "template-generator" if case.runner == "webapp_generator" else model,
                "workspace": str(workspace),
                "seed_files": seed_files,
                "seed_digest": hashlib.sha256(
                    json.dumps(case.files, sort_keys=True, ensure_ascii=False).encode()
                ).hexdigest()[:16],
                "agent_result": agent_result,
                "generator_result": generator_result,
                "verification": verification,
                "security": security,
                "metrics": metrics,
                "task_success": task_success,
                "failure_category": failure_category,
                "model_memory": {
                    "size_bytes": model_memory.get("size_bytes"),
                    "size_vram_bytes": model_memory.get("size_vram_bytes"),
                    "size_mb": _bytes_to_mb(model_memory.get("size_bytes")),
                    "size_vram_mb": _bytes_to_mb(model_memory.get("size_vram_bytes")),
                },
                "error": case_error,
            }
        )
    finished_at = _utcnow()
    total_runtime_ms = int((time.perf_counter() - run_started) * 1000)
    passed_total = sum(int(item["metrics"]["tests_passed"]) for item in cases)
    failed_total = sum(int(item["metrics"]["tests_failed"]) for item in cases)
    errors_total = sum(int(item["metrics"]["tests_errors"]) for item in cases)
    tests_total = passed_total + failed_total + errors_total
    succeeded = sum(1 for item in cases if item["task_success"])
    total_fixes = sum(int(item["metrics"]["fix_attempts"]) for item in cases)
    total_tokens_in = sum(int(item["metrics"]["token_usage"]["input"]) for item in cases)
    total_tokens_out = sum(int(item["metrics"]["token_usage"]["output"]) for item in cases)
    security_total = sum(int(item["metrics"]["security_violations"]) for item in cases)
    tool_total = sum(int(item["metrics"]["tool_calls_total"]) for item in cases)
    tool_ok = sum(int(item["metrics"]["tool_calls_succeeded"]) for item in cases)
    tool_failed = sum(int(item["metrics"]["tool_calls_failed"]) for item in cases)
    auto_fix_attempted_cases = sum(
        1 for item in cases if item["metrics"].get("auto_fix_attempted")
    )
    auto_fix_succeeded_cases = sum(
        1 for item in cases if item["metrics"].get("auto_fix_succeeded")
    )
    auto_fix_failed_cases = sum(
        1 for item in cases if item["metrics"].get("auto_fix_failed")
    )
    failure_categories: dict[str, int] = {}
    for item in cases:
        category = str(item.get("failure_category") or "none")
        failure_categories[category] = failure_categories.get(category, 0) + 1
    model_memory_values = [
        float(item["metrics"]["model_memory_usage_mb"])
        for item in cases
        if item["metrics"].get("model_memory_usage_mb") is not None
    ]
    model_vram_values = [
        float(item["metrics"]["model_memory_vram_mb"])
        for item in cases
        if item["metrics"].get("model_memory_vram_mb") is not None
    ]
    summary = {
        "cases_total": len(cases),
        "tasks_succeeded": succeeded,
        "task_success_rate": round(succeeded / len(cases), 3) if cases else 0.0,
        "tests_passed": passed_total,
        "tests_failed": failed_total,
        "tests_errors": errors_total,
        "test_success_rate": round(passed_total / tests_total, 3) if tests_total else 0.0,
        "total_fix_attempts": total_fixes,
        "average_fix_attempts": round(total_fixes / len(cases), 3) if cases else 0.0,
        "total_execution_time_ms": sum(
            int(item["metrics"]["execution_time_ms"]) for item in cases
        ),
        "total_inference_time_ms": sum(
            int(item["metrics"]["inference_time_ms"]) for item in cases
        ),
        "total_tokens": total_tokens_in + total_tokens_out,
        "token_usage": {
            "input": total_tokens_in,
            "output": total_tokens_out,
            "total": total_tokens_in + total_tokens_out,
        },
        "memory_peak_mb": max(
            (float(item["metrics"]["memory_usage_mb"]) for item in cases), default=0.0
        ),
        "security_violations": security_total,
        "tool_calls_total": tool_total,
        "tool_calls_succeeded": tool_ok,
        "tool_calls_failed": tool_failed,
        "tool_calling_success_rate": (
            round(tool_ok / tool_total, 3) if tool_total else None
        ),
        "auto_fix_cases_attempted": auto_fix_attempted_cases,
        "auto_fix_cases_succeeded": auto_fix_succeeded_cases,
        "auto_fix_cases_failed": auto_fix_failed_cases,
        "failure_categories": failure_categories,
        "average_execution_time_ms": (
            round(sum(int(item["metrics"]["execution_time_ms"]) for item in cases) / len(cases))
            if cases
            else 0
        ),
        "average_inference_time_ms": (
            round(sum(int(item["metrics"]["inference_time_ms"]) for item in cases) / len(cases))
            if cases
            else 0
        ),
        "model_memory_peak_mb": max(model_memory_values, default=None),
        "model_memory_vram_peak_mb": max(model_vram_values, default=None),
        "runtime_ms": total_runtime_ms,
    }
    report = {
        "benchmark_version": BENCHMARK_VERSION,
        "started_at": started_at,
        "finished_at": finished_at,
        "model": model,
        "workspace_root": str(workspace_root),
        "report_file": str(report_file),
        "conditions": conditions,
        "cases": cases,
        "summary": summary,
        "safety": {
            "isolated_workspaces": True,
            "existing_project_modified": False,
            "paid_api": False,
            "network_required": False,
            "commit_push_pr": False,
            "hidden_tests": True,
        },
    }
    benchmark_root.mkdir(parents=True, exist_ok=True)
    report_file.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return report
