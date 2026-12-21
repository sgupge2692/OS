from __future__ import annotations

from core.completion_verification import (
    compare_workspace_files,
    extract_required_files,
    snapshot_workspace_files,
    task_requires_changes,
    task_requires_tests,
    verify_task_completion,
)
from core.step_budget import StepBudget, compact_messages


def test_workspace_snapshot_detects_add_modify_remove_without_secret(tmp_path):
    (tmp_path / "app.py").write_text("value = 1\n", encoding="utf-8")
    (tmp_path / "old.txt").write_text("old\n", encoding="utf-8")
    (tmp_path / ".env").write_text("SECRET=1\n", encoding="utf-8")
    before = snapshot_workspace_files(tmp_path)
    assert "app.py" in before
    assert ".env" not in before
    (tmp_path / "app.py").write_text("value = 2\n", encoding="utf-8")
    (tmp_path / "new.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "old.txt").unlink()
    changes = compare_workspace_files(before, snapshot_workspace_files(tmp_path))
    assert changes["modified"] == ["app.py"]
    assert changes["added"] == ["new.py"]
    assert changes["removed"] == ["old.txt"]
    assert changes["changed"] is True


def test_required_files_and_change_requirement_detection():
    text = (
        "legacy.py の処理を pricing.py に抽出し、README と Docker Compose を"
        "追加してください。テストは変更しないでください。"
    )
    required = extract_required_files(text)
    assert "legacy.py" in required
    assert "pricing.py" in required
    assert "README.md" in required
    assert task_requires_changes(text) is True
    assert task_requires_changes("事実を調査して説明のみ行う") is False
    assert task_requires_changes("テストを通して", tests_passed=True) is False
    assert task_requires_changes("テストを通して", tests_passed=False) is True
    assert task_requires_tests(
        "app.py を作る", test_command_detected=False, has_test_results=False
    ) is False
    assert task_requires_tests(
        "pytest を通してください", test_command_detected=False, has_test_results=False
    ) is True


def test_verify_task_completion_rejects_missing_diff_files_and_tests(tmp_path):
    (tmp_path / "calculator.py").write_text(
        "def apply_discount(price, percent):\n    return price\n", encoding="utf-8"
    )
    before = snapshot_workspace_files(tmp_path)
    verification = verify_task_completion(
        task="calculator.py の apply_discount を修正し、pytest を成功させてください",
        workspace=tmp_path,
        before_files=before,
        tests=[],
        api_contract={"compatible": True, "breaking_changes": []},
        test_integrity={"unchanged": True},
        api_preservation_required=False,
        acceptance_criteria=[
            "calculator.py の apply_discount を修正する",
            "pytest が成功する",
        ],
        test_command_detected=False,
    )
    assert verification["ok"] is False
    reasons = "\n".join(verification["reasons"])
    assert "差分がありません" in reasons
    assert "テストが実行されていません" in reasons

    (tmp_path / "calculator.py").write_text(
        "def apply_discount(price, percent):\n"
        "    return price - price * percent / 100\n",
        encoding="utf-8",
    )
    verification = verify_task_completion(
        task="calculator.py の apply_discount を修正し、pytest を成功させてください",
        workspace=tmp_path,
        before_files=before,
        tests=[{"outcome": "passed"}],
        api_contract={"compatible": True, "breaking_changes": []},
        test_integrity={"unchanged": True},
        api_preservation_required=False,
        acceptance_criteria=["pytest が成功する"],
        test_command_detected=True,
    )
    assert verification["ok"] is True
    assert verification["changed_files"]["modified"] == ["calculator.py"]


def test_verify_task_completion_checks_criteria_symbols(tmp_path):
    (tmp_path / "tasks.py").write_text("class Repo:\n    pass\n", encoding="utf-8")
    before = snapshot_workspace_files(tmp_path)
    criteria = [
        "update_task(task_id, title=None, completed=None) -> bool を追加する",
    ]
    verification = verify_task_completion(
        task="tasks.py を実装して",
        workspace=tmp_path,
        before_files=before,
        tests=[{"outcome": "passed"}],
        api_contract={"compatible": True, "breaking_changes": []},
        test_integrity={"unchanged": True},
        api_preservation_required=False,
        acceptance_criteria=criteria,
        test_command_detected=False,
    )
    assert verification["ok"] is False
    assert any("update_task" in reason for reason in verification["reasons"])

    (tmp_path / "tasks.py").write_text(
        "class Repo:\n"
        "    def update_task(self, task_id, title=None, completed=None) -> bool:\n"
        "        return True\n",
        encoding="utf-8",
    )
    verification = verify_task_completion(
        task="tasks.py を実装して",
        workspace=tmp_path,
        before_files=before,
        tests=[{"outcome": "passed"}],
        api_contract={"compatible": True, "breaking_changes": []},
        test_integrity={"unchanged": True},
        api_preservation_required=False,
        acceptance_criteria=criteria,
        test_command_detected=False,
    )
    assert verification["ok"] is True


def test_step_budget_checkpoints_replans_and_context_compaction():
    budget = StepBudget(max_steps=4)
    assert budget.enter_step(1) == 3
    assert budget.maybe_checkpoint(1, {"files_changed": []}) is None
    assert budget.enter_step(2) == 2
    checkpoint = budget.maybe_checkpoint(
        2, {"files_changed": ["app.py"], "latest_test_outcome": "failed"}
    )
    assert checkpoint is not None
    assert checkpoint["record"]["kind"] == "finalize"
    assert budget.maybe_checkpoint(2, {}) is None
    budget.note_replan(step=2, category="stall", error_code="duplicate_call")
    assert budget.as_dict()["replans"] == 1
    assert budget.as_dict()["replan_events"][0]["category"] == "stall"

    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "task"},
    ]
    for index in range(30):
        messages.append({"role": "assistant", "content": f"a{index}"})
    compacted, changed = compact_messages(
        messages, summary_text="summary", max_messages=10
    )
    assert changed is True
    assert len(compacted) <= 10
    assert compacted[0] == messages[0]
    assert compacted[1] == messages[1]
    assert compacted[2]["content"] == "summary"
