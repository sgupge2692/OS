from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from agents.local_coding_agent import LocalCodingAgent
from core.agent_control import control_center
from core.config import Settings
from core.execution_trace import (
    AUTO_FIX_ATTEMPTED,
    COMPLETION_VERIFIED,
    FILE_CHANGED,
    STEP_LIMIT_REACHED,
    TASK_COMPLETED,
    TASK_FAILED,
    TASK_STARTED,
    TEST_COMPLETED,
    TOOL_CALLED,
    TOOL_COMPLETED,
    TRACE_LOG_NAME,
    ExecutionTraceRecorder,
    normalize_event,
)
from core.llm import ChatResult
from services.gui_server import render_control


class TraceProvider:
    name = "scripted"

    def __init__(self, responses):
        self.responses = list(responses)

    def chat(self, model, messages, **kwargs):
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return ChatResult(
            model=model,
            content=item.get("content", ""),
            tool_calls=item.get("tool_calls", []),
            metrics={
                "prompt_eval_count": 10,
                "eval_count": 4,
                "wall_ms": 25,
            },
        )


def _tool(name, **arguments):
    return {"content": json.dumps({"tool": name, "arguments": arguments})}


def _final(summary="done"):
    return {"content": json.dumps({"final": {"summary": summary}})}


def _settings(tmp_path):
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


def _agent(cfg, workspace, responses, **kwargs):
    workspace.mkdir(parents=True, exist_ok=True)
    return LocalCodingAgent(
        TraceProvider(responses),
        model="trace-model",
        workspace=workspace,
        log_file=cfg.data_root / "logs" / "coding_agent.jsonl",
        **kwargs,
    )


def _trace_path(cfg):
    return cfg.data_root / "logs" / TRACE_LOG_NAME


def _trace_rows(cfg):
    path = _trace_path(cfg)
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _event_data(events, name):
    return [event["data"] for event in events if event["event"] == name]


def test_execution_trace_normal_flow_control_center_and_gui(tmp_path):
    cfg = _settings(tmp_path)
    agent = _agent(
        cfg,
        tmp_path / "workspace",
        [
            _tool(
                "write_file",
                path="math_utils.py",
                content="def add(a, b):\n    return a + b\n",
            ),
            _tool(
                "write_file",
                path="test_math_utils.py",
                content=(
                    "from math_utils import add\n\n"
                    "def test_add():\n    assert add(1, 2) == 3\n"
                ),
            ),
            _tool("run_tests"),
            _final("足し算ユーティリティを実装し、テストが通った"),
        ],
        max_steps=4,
    )

    result = agent.run("足し算ユーティリティを作る")

    assert result.status == "completed"
    assert result.trace_id
    assert len(result.trace_id) == 16
    events = result.execution_trace
    names = [event["event"] for event in events]
    assert names[0] == TASK_STARTED
    assert names[-1] == TASK_COMPLETED
    assert names.count(TOOL_CALLED) == 3
    assert names.count(TOOL_COMPLETED) == 3
    assert names.count(FILE_CHANGED) == 2
    assert names.count(TEST_COMPLETED) == 1
    assert names.count(COMPLETION_VERIFIED) == 1
    assert AUTO_FIX_ATTEMPTED not in names
    assert STEP_LIMIT_REACHED not in names
    assert all(event["trace_id"] == result.trace_id for event in events)
    assert _trace_rows(cfg) == events

    task_started = _event_data(events, TASK_STARTED)[0]
    assert task_started["model"] == "trace-model"
    assert task_started["max_steps"] == 4
    assert task_started["max_fixes"] == 3
    assert task_started["workspace"].startswith("<path:")

    changed = _event_data(events, FILE_CHANGED)
    assert [item["path"] for item in changed] == [
        "math_utils.py",
        "test_math_utils.py",
    ]
    test_done = _event_data(events, TEST_COMPLETED)[0]
    assert test_done["outcome"] == "passed"
    assert test_done["tests_passed"] >= 1
    assert test_done["tests_failed"] == 0
    completion = _event_data(events, COMPLETION_VERIFIED)[0]
    assert completion["ok"] is True
    assert completion["reasons"] == []

    done = _event_data(events, TASK_COMPLETED)[0]
    assert done["status"] == "completed"
    assert done["steps"] == 4
    assert done["files_changed_count"] == 2
    assert done["tests_passed"] >= 1
    assert done["llm_calls"] == 4
    assert done["tokens_in"] == 40
    assert done["tokens_out"] == 16
    assert done["inference_ms"] == 100
    assert done["security_violations"] == 0
    assert done["failure_category"] == ""

    data = control_center(cfg, now=datetime(2026, 12, 21, tzinfo=UTC))
    assert data["execution_trace_meta"]["available"] is True
    assert data["execution_trace_meta"]["event_count"] == len(events)
    assert data["execution_trace_meta"]["skipped"] == 0
    trace = data["execution_traces"][0]
    assert trace["trace_id"] == result.trace_id
    assert trace["status"] == "completed"
    assert trace["model"] == "trace-model"
    assert trace["task_type"] == "general"
    assert trace["steps"] == 4
    assert trace["tool_calls"] == 3
    assert trace["tool_failures"] == 0
    assert trace["files_changed_count"] == 2
    assert trace["files_changed"] == ["math_utils.py", "test_math_utils.py"]
    assert trace["test_runs"] == 1
    assert trace["tests_passed"] >= 1
    assert trace["completion"]["ok"] is True
    assert trace["tokens_in"] == 40
    assert trace["tokens_out"] == 16
    assert trace["event_count"] == len(events)
    model = data["execution_trace_models"][0]
    assert model["model"] == "trace-model"
    assert model["runs"] == 1
    assert model["failures"] == 0
    assert model["tokens_in"] == 40
    assert model["tokens_out"] == 16
    assert model["inference_ms"] == 100
    assert model["llm_calls"] == 4

    html = render_control(cfg)
    assert "実行トレース（Execution Trace）" in html
    assert result.trace_id in html
    assert "最新トレースのタイムライン" in html
    assert "実行トレース モデル使用量" in html
    assert "COMPLETION_VERIFIED" in html
    assert not cfg.database.exists()
    assert not (cfg.data_root / "gui_operations.db").exists()


def test_execution_trace_records_tool_failure_and_invalid_tool(tmp_path):
    cfg = _settings(tmp_path)
    agent = _agent(
        cfg,
        tmp_path / "workspace",
        [
            _tool("write_file", content="x = 1\n"),
            _tool("not_a_real_tool", value=1),
        ],
        max_steps=2,
    )

    result = agent.run("ファイルを作る")

    assert result.status == "incomplete"
    events = result.execution_trace
    tool_done = _event_data(events, TOOL_COMPLETED)
    assert tool_done[0]["tool"] == "write_file"
    assert tool_done[0]["ok"] is False
    assert tool_done[0]["error_code"] == "missing_argument"
    assert tool_done[0]["error_category"] == "protocol"
    assert tool_done[1]["tool"] == "not_a_real_tool"
    assert tool_done[1]["ok"] is False
    assert tool_done[1]["error_code"] == "unknown_tool"
    assert tool_done[1]["error_category"] == "protocol"
    limits = _event_data(events, STEP_LIMIT_REACHED)
    assert limits == [
        {
            "step": 2,
            "max_steps": 2,
            "used_steps": 2,
            "remaining_steps": 0,
            "reason": "max_steps",
        }
    ]
    failed = _event_data(events, TASK_FAILED)[0]
    assert failed["status"] == "incomplete"
    assert "missing_argument" in failed["error_codes"]
    assert "unknown_tool" in failed["error_codes"]
    assert failed["invalid_tool_calls"] == 2


def test_execution_trace_records_auto_fix_failure(tmp_path):
    cfg = _settings(tmp_path)
    agent = _agent(
        cfg,
        tmp_path / "workspace",
        [
            _tool(
                "write_file",
                path="math_utils.py",
                content="def add(a, b):\n    return a - b\n",
            ),
            _tool(
                "write_file",
                path="test_math_utils.py",
                content=(
                    "from math_utils import add\n\n"
                    "def test_add():\n    assert add(1, 2) == 3\n"
                ),
            ),
            _tool("run_tests"),
        ],
        max_steps=5,
        max_fixes=1,
    )

    result = agent.run("足し算ユーティリティを作る")

    assert result.status == "incomplete"
    assert result.fixes == 1
    events = result.execution_trace
    tests = _event_data(events, TEST_COMPLETED)
    assert len(tests) == 1
    assert tests[0]["outcome"] == "failed"
    assert tests[0]["ok"] is False
    assert tests[0]["tests_failed"] >= 1
    fixes = _event_data(events, AUTO_FIX_ATTEMPTED)
    assert fixes == [
        {
            "step": 3,
            "attempt": 1,
            "max_fixes": 1,
            "failed_tests": 1,
            "outcome": "limit_reached",
        }
    ]
    failed = _event_data(events, TASK_FAILED)[0]
    assert failed["status"] == "incomplete"
    assert failed["failure_category"] == "fix_limit"
    assert failed["fixes"] == 1
    assert failed["tests_failed"] >= 1
    assert events[-1]["event"] == TASK_FAILED


def test_execution_trace_records_completion_verification_failure(tmp_path):
    cfg = _settings(tmp_path)
    agent = _agent(
        cfg,
        tmp_path / "workspace",
        [_final("完了しました")],
        max_steps=1,
    )

    result = agent.run("pytest テストを追加して実装する")

    assert result.status == "incomplete"
    events = result.execution_trace
    verified = _event_data(events, COMPLETION_VERIFIED)
    assert len(verified) == 1
    assert verified[0]["ok"] is False
    assert verified[0]["reasons"]
    assert verified[0]["rejection_count"] == 0
    limits = _event_data(events, STEP_LIMIT_REACHED)
    assert len(limits) == 1
    assert limits[0]["reason"] == "completion_verification"
    assert limits[0]["max_steps"] == 1
    failed = _event_data(events, TASK_FAILED)[0]
    assert failed["status"] == "incomplete"
    assert failed["failure_category"]


def test_execution_trace_records_max_steps(tmp_path):
    cfg = _settings(tmp_path)
    agent = _agent(
        cfg,
        tmp_path / "workspace",
        [_tool("list_files")],
        max_steps=1,
    )

    result = agent.run("ファイル一覧を確認して実装する")

    assert result.status == "incomplete"
    events = result.execution_trace
    limits = _event_data(events, STEP_LIMIT_REACHED)
    assert limits == [
        {
            "step": 1,
            "max_steps": 1,
            "used_steps": 1,
            "remaining_steps": 0,
            "reason": "max_steps",
        }
    ]
    failed = _event_data(events, TASK_FAILED)[0]
    assert failed["status"] == "incomplete"
    assert failed["failure_category"] == "max_steps"
    assert events[-1]["event"] == TASK_FAILED


def test_execution_trace_concurrent_runs_have_unique_trace_ids(tmp_path):
    cfg = _settings(tmp_path)
    trace_path = _trace_path(cfg)

    def run_one(name: str):
        workspace = tmp_path / f"workspace_{name}"
        workspace.mkdir()
        agent = LocalCodingAgent(
            TraceProvider(
                [
                    _tool("write_file", path=f"{name}.py", content="value = 1\n"),
                    _final("done"),
                ]
            ),
            model="concurrent-model",
            workspace=workspace,
            trace_file=trace_path,
        )
        return agent.run("ファイルを作る")

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run_one, ["alpha", "beta"]))

    assert len({result.trace_id for result in results}) == 2
    rows = _trace_rows(cfg)
    assert len(rows) == sum(len(result.execution_trace) for result in results)
    assert all(row["trace_id"] in {r.trace_id for r in results} for row in rows)
    for result in results:
        own = [row for row in rows if row["trace_id"] == result.trace_id]
        assert own[0]["event"] == TASK_STARTED
        assert own[-1]["event"] == TASK_COMPLETED
        assert all(row["trace_id"] == result.trace_id for row in own)
    data = control_center(cfg)
    assert len(data["execution_traces"]) == 2
    assert {trace["trace_id"] for trace in data["execution_traces"]} == {
        result.trace_id for result in results
    }


def test_execution_trace_reusing_agent_gets_new_trace_id(tmp_path):
    cfg = _settings(tmp_path)
    agent = _agent(
        cfg,
        tmp_path / "workspace",
        [
            _tool("write_file", path="first.py", content="first = 1\n"),
            _final("done"),
            _tool("write_file", path="second.py", content="second = 2\n"),
            _final("done"),
        ],
        max_steps=3,
    )

    first = agent.run("first.py を作る")
    second = agent.run("second.py を作る")

    assert first.status == "completed"
    assert second.status == "completed"
    assert first.trace_id != second.trace_id
    rows = _trace_rows(cfg)
    assert {row["trace_id"] for row in rows} == {first.trace_id, second.trace_id}
    assert len([row for row in rows if row["trace_id"] == first.trace_id]) == len(
        first.execution_trace
    )
    assert len([row for row in rows if row["trace_id"] == second.trace_id]) == len(
        second.execution_trace
    )


def test_execution_trace_skips_corrupt_log_and_resanitizes(tmp_path):
    cfg = _settings(tmp_path)
    path = _trace_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    valid_start = {
        "timestamp": "2026-12-20T00:00:00+00:00",
        "trace_id": "trace-corrupt",
        "event": TASK_STARTED,
        "seq": 1,
        "data": {
            "model": "m",
            "workspace": "/Users/alice/private/project",
            "task_type": "general",
            "max_steps": 2,
            "max_fixes": 1,
            "raw_output": "RAW_SECRET_VALUE",
        },
    }
    valid_end = {
        "timestamp": "2026-12-20T00:00:02+00:00",
        "trace_id": "trace-corrupt",
        "event": TASK_COMPLETED,
        "seq": 2,
        "data": {
            "status": "completed",
            "model": "m",
            "duration_ms": 2000,
            "steps": 2,
            "files_changed_count": 1,
            "tests_passed": 1,
            "tests_failed": 0,
            "fixes": 0,
            "tokens_in": 5,
            "tokens_out": 2,
            "inference_ms": 20,
            "llm_calls": 2,
            "security_violations": 0,
            "invalid_tool_calls": 0,
            "error_codes": [],
            "failure_category": "",
            "raw_output": "RAW_SECRET_VALUE",
        },
    }
    lines = [
        "{broken json",
        json.dumps(["not", "a", "dict"]),
        json.dumps(
            {
                "timestamp": "2026-12-20T00:00:00+00:00",
                "trace_id": "trace-corrupt",
                "event": "UNKNOWN_EVENT",
                "seq": 1,
            }
        ),
        json.dumps(
            {
                "timestamp": "bad-time",
                "trace_id": "trace-corrupt",
                "event": TASK_STARTED,
                "seq": 1,
            }
        ),
        json.dumps(valid_start),
        json.dumps(valid_end),
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    data = control_center(cfg)
    assert data["execution_trace_meta"]["available"] is True
    assert data["execution_trace_meta"]["skipped"] == 4
    assert data["execution_trace_meta"]["event_count"] == 2
    assert len(data["execution_traces"]) == 1
    trace = data["execution_traces"][0]
    assert trace["trace_id"] == "trace-corrupt"
    assert trace["status"] == "completed"
    assert trace["started_at"] == "2026-12-20T00:00:00+00:00"
    assert trace["workspace"].startswith("<path:")
    assert all("raw_output" not in event["data"] for event in trace["events"])
    encoded = json.dumps(data, ensure_ascii=False)
    assert "RAW_SECRET_VALUE" not in encoded
    assert "/Users/alice" not in encoded
    html = render_control(cfg)
    assert "trace-corrupt" in html
    assert "RAW_SECRET_VALUE" not in html
    assert "/Users/alice" not in html


def test_execution_trace_prevents_secret_and_raw_output_leakage(tmp_path):
    cfg = _settings(tmp_path)
    secret = "sk-1234567890abcdef"
    password = "hunter2-secret-password"
    task = f"API_KEY={secret} を含むファイルを作る"
    agent = _agent(
        cfg,
        tmp_path / "workspace",
        [
            _tool(
                "write_file",
                path="app.py",
                content=f'API_KEY = "{secret}"\nPASSWORD = "{password}"\n',
            ),
            _final("完了"),
        ],
    )

    result = agent.run(task)

    assert result.status == "completed"
    trace_text = _trace_path(cfg).read_text(encoding="utf-8")
    assert secret not in trace_text
    assert password not in trace_text
    assert "API_KEY" not in trace_text
    assert "PASSWORD" not in trace_text
    data = control_center(cfg)
    encoded = json.dumps(data, ensure_ascii=False)
    assert secret not in encoded
    assert password not in encoded
    assert "API_KEY" not in encoded

    direct_path = tmp_path / "direct_trace.jsonl"
    recorder = ExecutionTraceRecorder("direct-trace", direct_path)
    recorder.record(
        FILE_CHANGED,
        path="/Users/alice/project/app.py",
        tool="write_file",
        step=1,
        changed_files_count=1,
    )
    recorder.record(
        TOOL_COMPLETED,
        tool="write_file",
        step=1,
        ok=False,
        duration_ms=3,
        error_code=f"password={password}",
        error_category="tool_error",
        security_violation=True,
        raw_output=f"API_KEY={secret}",
    )
    recorder.record(
        COMPLETION_VERIFIED,
        step=1,
        ok=False,
        reasons=["不足: /Users/alice/project/app.py がありません"],
        rejection_count=1,
        api_compatible=True,
        tests_unchanged=True,
        remaining_steps=0,
    )
    recorder.record(
        TASK_FAILED,
        status="error",
        model="m",
        duration_ms=10,
        failure_category="tool_error",
        steps=1,
        files_changed_count=1,
        tests_passed=0,
        tests_failed=0,
        fixes=0,
        tokens_in=1,
        tokens_out=1,
        inference_ms=1,
        llm_calls=1,
        security_violations=1,
        invalid_tool_calls=0,
        error_codes=[f"password={password}", secret],
        raw_output=secret,
    )
    direct_text = direct_path.read_text(encoding="utf-8")
    assert secret not in direct_text
    assert password not in direct_text
    assert "/Users/alice" not in direct_text
    assert "raw_output" not in direct_text
    assert "<path:" in direct_text
    rows = [
        normalize_event(json.loads(line))
        for line in direct_text.splitlines()
        if line.strip()
    ]
    assert all(row is not None for row in rows)
    assert all("raw_output" not in row["data"] for row in rows)


def test_control_center_empty_trace_does_not_create_files(tmp_path):
    cfg = _settings(tmp_path)
    data = control_center(cfg, now=datetime(2026, 12, 21, tzinfo=UTC))

    assert data["execution_traces"] == []
    assert data["execution_trace_models"] == []
    assert data["execution_trace_meta"] == {
        "available": False,
        "event_count": 0,
        "skipped": 0,
        "error": None,
    }
    assert not _trace_path(cfg).exists()
    assert not cfg.data_root.exists()
    assert not cfg.database.exists()
    assert not (cfg.data_root / "gui_operations.db").exists()
