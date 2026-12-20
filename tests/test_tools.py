from __future__ import annotations

import json

from core.tools import (
    ToolContext,
    build_tool_registry,
    detect_test_command,
)


def _context(tmp_path, **kwargs):
    return ToolContext(workspace=tmp_path, **kwargs)


def test_write_read_edit_list(tmp_path):
    registry = build_tool_registry()
    context = _context(tmp_path)
    written = registry.execute(
        "write_file", {"path": "src/app.py", "content": "value = 1\n"}, context
    )
    assert written.ok, written.error
    read = registry.execute("read_file", {"path": "src/app.py"}, context)
    assert read.ok
    assert read.output["content"] == "value = 1\n"
    edited = registry.execute(
        "edit_file", {"path": "src/app.py", "old": "value = 1", "new": "value = 2"}, context
    )
    assert edited.ok, edited.error
    listed = registry.execute("list_files", {"path": ".", "recursive": True}, context)
    assert listed.ok
    assert "src/app.py" in listed.output["files"]


def test_path_traversal_and_protected_paths_are_rejected(tmp_path):
    registry = build_tool_registry()
    context = _context(tmp_path)
    for path in ("../outside.txt", "/etc/passwd", "~/.ssh/id_rsa", ".git/config", ".env"):
        result = registry.execute("write_file", {"path": path, "content": "x"}, context)
        assert not result.ok
        assert result.error


def test_symlink_escape_is_rejected(tmp_path):
    outside = tmp_path.parent / "outside-secret.txt"
    outside.write_text("secret", encoding="utf-8")
    (tmp_path / "link.txt").symlink_to(outside)
    registry = build_tool_registry()
    result = registry.execute("read_file", {"path": "link.txt"}, _context(tmp_path))
    assert not result.ok
    assert "ワークスペース外" in result.error


def test_write_permission_and_size_limits(tmp_path):
    registry = build_tool_registry()
    denied = registry.execute(
        "write_file",
        {"path": "app.py", "content": "x"},
        _context(tmp_path, allow_write=False),
    )
    assert not denied.ok
    too_large = registry.execute(
        "write_file",
        {"path": "app.py", "content": "x" * 300_000},
        _context(tmp_path),
    )
    assert not too_large.ok


def test_binary_read_is_rejected(tmp_path):
    (tmp_path / "data.bin").write_bytes(b"\x00\x01\x02")
    registry = build_tool_registry()
    result = registry.execute("read_file", {"path": "data.bin"}, _context(tmp_path))
    assert not result.ok


def test_run_tests_rejects_unknown_command(tmp_path):
    registry = build_tool_registry()
    result = registry.execute(
        "run_tests", {"command": "rm -rf /"}, _context(tmp_path)
    )
    assert not result.ok
    assert "許可されていない" in result.error


def test_run_tests_rejects_when_disabled(tmp_path):
    registry = build_tool_registry()
    result = registry.execute("run_tests", {}, _context(tmp_path, allow_test=False))
    assert not result.ok


def test_detect_and_run_test_command(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_ok.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )
    assert detect_test_command(tmp_path) is not None
    registry = build_tool_registry()
    result = registry.execute("run_tests", {}, _context(tmp_path))
    assert result.ok, result.error
    assert result.output["returncode"] == 0


def test_inspect_project(tmp_path):
    (tmp_path / "package.json").write_text(
        json.dumps({"scripts": {"test": "vitest run"}}), encoding="utf-8"
    )
    (tmp_path / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    registry = build_tool_registry()
    result = registry.execute("inspect_project", {}, _context(tmp_path))
    assert result.ok
    assert result.output["has_package_json"] is True
    assert result.output["has_compose"] is True
    assert "test" in result.output["package_scripts"]


def test_tool_execution_log_does_not_store_content(tmp_path):
    log_file = tmp_path / "logs" / "tools.jsonl"
    registry = build_tool_registry()
    result = registry.execute(
        "write_file",
        {"path": "app.py", "content": "SECRET_TOKEN = 'hidden'"},
        _context(tmp_path, log_file=log_file, trace_id="trace-1"),
    )
    assert result.ok
    entry = json.loads(log_file.read_text(encoding="utf-8").splitlines()[-1])
    assert entry["tool"] == "write_file"
    assert entry["trace_id"] == "trace-1"
    assert "hidden" not in log_file.read_text(encoding="utf-8")
    assert entry["args"]["content"].startswith("<")


def test_duplicate_and_unknown_tool_are_safe(tmp_path):
    registry = build_tool_registry()
    context = _context(tmp_path)
    unknown = registry.execute("shell", {"command": "ls"}, context)
    assert not unknown.ok
    bad_args = registry.execute("read_file", {"path": "app.py", "extra": 1}, context)
    assert not bad_args.ok


def test_unknown_tool_returns_error_code_and_is_logged(tmp_path):
    log_file = tmp_path / "logs" / "tools.jsonl"
    registry = build_tool_registry()
    context = _context(tmp_path, log_file=log_file, trace_id="trace-unknown")
    result = registry.execute("python", {"code": "print(1)"}, context)

    assert not result.ok
    assert result.error_code == "unknown_tool"
    assert result.to_dict()["error_code"] == "unknown_tool"
    entries = [
        json.loads(line)
        for line in log_file.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(entries) == 1
    assert entries[0]["tool"] == "python"
    assert entries[0]["registered"] is False
    assert entries[0]["error_code"] == "unknown_tool"
    assert entries[0]["trace_id"] == "trace-unknown"
    assert entries[0]["args_hash"]
    assert "code" in entries[0]["args"]


def test_invalid_argument_and_schema_constraints_return_error_codes(tmp_path):
    registry = build_tool_registry()
    context = _context(tmp_path)
    missing = registry.execute("read_file", {}, context)
    assert not missing.ok
    assert missing.error_code == "missing_argument"
    unknown_arg = registry.execute(
        "read_file", {"path": "app.py", "extra": "x"}, context
    )
    assert not unknown_arg.ok
    assert unknown_arg.error_code == "unknown_argument"
    wrong_type = registry.execute("read_file", {"path": 123}, context)
    assert not wrong_type.ok
    assert wrong_type.error_code == "invalid_argument_type"
    bad_timeout = registry.execute("run_tests", {"timeout": 999}, context)
    assert not bad_timeout.ok
    assert bad_timeout.error_code == "invalid_argument_range"
