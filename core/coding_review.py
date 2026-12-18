"""Coding Agent の変更を Multi-Agent Review と PR 提案へ接続する。

ワークスペース内の現在のファイルからレビュー用スナップショット差分を生成し、
既存の Multi-Agent Review に渡す。commit / push / PR 作成は一切実行しない。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from agents.agent_company import merge_decisions
from agents.multi_agent_review import DECISION_LABELS, ReviewError, review_change

MAX_REVIEW_FILES = 80
MAX_FILE_BYTES = 256_000
SECRET_NAMES = {".env", ".env.local", "id_rsa", "id_ed25519", "credentials.json"}
SECRET_SUFFIXES = (".pem", ".key")


class CodingReviewError(ValueError):
    """レビュー・PR 提案の入力エラー。"""


def _safe_relative(workspace: Path, raw: str) -> Path:
    if not isinstance(raw, str) or not raw.strip():
        raise CodingReviewError("変更ファイル名が空です")
    relative = Path(raw)
    if relative.is_absolute() or ".." in relative.parts:
        raise CodingReviewError(f"ワークスペース外のファイルです: {raw}")
    root = workspace.resolve()
    target = (root / relative).resolve()
    if root not in target.parents:
        raise CodingReviewError(f"ワークスペース外のファイルです: {raw}")
    if target.name in SECRET_NAMES or target.suffix in SECRET_SUFFIXES:
        raise CodingReviewError(f"秘密情報らしきファイルはレビューしません: {raw}")
    return target


def workspace_snapshot_diff(workspace: Path, files_changed: list[str]) -> str:
    """変更ファイルの現在内容を追加差分として表現するレビュー用スナップショット。"""
    root = workspace.expanduser().resolve()
    if not root.is_dir():
        raise CodingReviewError(f"ワークスペースが見つかりません: {root}")
    if len(files_changed) > MAX_REVIEW_FILES:
        raise CodingReviewError(f"レビュー対象は {MAX_REVIEW_FILES} ファイル以内です")
    chunks: list[str] = []
    for raw in files_changed:
        target = _safe_relative(root, raw)
        if not target.is_file():
            continue
        if target.stat().st_size > MAX_FILE_BYTES:
            raise CodingReviewError(f"ファイルが大きすぎます: {raw}")
        try:
            content = target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise CodingReviewError(f"テキストとして読めません: {raw}") from exc
        if "\x00" in content:
            raise CodingReviewError(f"バイナリファイルはレビューできません: {raw}")
        lines = content.splitlines()
        relative = target.relative_to(root).as_posix()
        header = [
            f"diff --git a/{relative} b/{relative}",
            "new file mode 100644",
            "--- /dev/null",
            f"+++ b/{relative}",
            f"@@ -0,0 +1,{len(lines)} @@",
        ]
        chunks.append("\n".join(header + [f"+{line}" for line in lines]) + "\n")
    if not chunks:
        raise CodingReviewError("レビュー対象のファイルがありません")
    return "".join(chunks)


def _test_counts(result: dict) -> tuple[int, int, int]:
    tests = result.get("tests") or []
    passed = sum(1 for item in tests if item.get("outcome") == "passed")
    failed = sum(1 for item in tests if item.get("outcome") == "failed")
    errors = sum(1 for item in tests if item.get("outcome") == "error")
    return passed, failed, errors


def _attach_design(payload: dict, design: dict) -> dict:
    payload["design"] = design
    payload["design_decision"] = design.get("decision")
    payload["design_requires_user_approval"] = bool(design.get("requires_user_approval"))
    payload["verification"] = design.get("verification")
    decision = merge_decisions(payload.get("decision"), design.get("decision"))
    payload["decision"] = decision
    payload["decision_label"] = DECISION_LABELS.get(decision, decision)
    payload["requires_user_approval"] = bool(payload.get("requires_user_approval")) or bool(
        design.get("requires_user_approval")
    )
    design_summary = design.get("summary")
    if design_summary:
        payload["summary"] = f"{payload.get('summary', '')} 設計レビュー: {design_summary}".strip()
    return payload


def review_coding_result(workspace: Path, result: dict, *, design: dict | None = None) -> dict:
    """Coding Agent 結果から決定的レビューを生成する。"""
    files = list(result.get("files_changed") or [])
    if not files:
        payload = {
            "decision": "not_reviewed",
            "decision_label": "レビュー対象なし",
            "requires_user_approval": False,
            "summary": "変更ファイルがないためレビューを省略しました。",
            "changed_files": [],
            "tests_basis": "test_commands",
        }
        return _attach_design(payload, design) if design else payload
    try:
        diff = workspace_snapshot_diff(workspace, files)
        passed, failed, errors = _test_counts(result)
        review = review_change(
            diff,
            tests_passed=passed,
            tests_failed=failed,
            tests_errors=errors,
        )
    except ReviewError as exc:
        raise CodingReviewError(str(exc)) from exc
    payload = review.to_dict()
    payload["decision_label"] = DECISION_LABELS.get(review.decision, review.decision)
    payload["tests_basis"] = "test_commands"
    payload["diff_basis"] = "workspace_snapshot_as_additions"
    if design is not None:
        payload = _attach_design(payload, design)
    return payload


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40].strip("-")
    return slug or "coding-change"


def build_pr_proposal(
    workspace: Path,
    result: dict,
    *,
    base: str = "main",
    branch: str | None = None,
    title: str | None = None,
    review: dict | None = None,
    design: dict | None = None,
) -> dict:
    """PR 作成の提案だけを返す。git / gh は実行しない。"""
    files = [str(item) for item in (result.get("files_changed") or [])]
    if not files:
        raise CodingReviewError("変更ファイルがないため PR を提案できません")
    model = str(result.get("model") or "unknown")
    summary = str(result.get("summary") or "Local Coding Agent の変更")
    pr_title = (title or summary.splitlines()[0] or "Local Coding Agent changes")[:120]
    pr_branch = branch or f"feature/{_slug(pr_title)}"
    tests = result.get("tests") or []
    test_lines = []
    for test in tests:
        command = " ".join(test.get("command") or []) or "-"
        test_lines.append(
            f"- `{command}`: {test.get('outcome')} (returncode={test.get('returncode')})"
        )
    if not test_lines:
        test_lines.append("- テスト実行なし")
    review_line = "未実行"
    if review and review.get("decision"):
        review_line = (
            f"{review.get('decision')} / 承認要否="
            f"{'必要' if review.get('requires_user_approval') else '不要'}"
        )
    body_lines = [
        "## Summary",
        f"- {summary}",
        f"- Model: `{model}`",
        "",
        "## Changes",
        *[f"- `{name}`" for name in files],
        "",
        "## Tests",
        *test_lines,
        "",
        "## Multi-Agent Review",
        f"- {review_line}",
        "",
    ]
    if design is not None:
        verification = design.get("verification") or {}
        body_lines.extend(
            [
                "## Design Review",
                f"- 判定: {design.get('decision_label') or design.get('decision')}",
                f"- 承認要否: {'必要' if design.get('requires_user_approval') else '不要'}",
                "- 独立検証: いいえ（同一実行の役職意見は独立検証ではない）",
                f"- 検証方法: {verification.get('method', 'unknown')}",
                "",
            ]
        )
    body_lines.extend(
        [
            "## Notes",
            "- Local Coding Agent が隔離ワークスペースに生成した変更です。",
            "- この提案は未実行です。内容を確認してからユーザー承認後に commit / push / PR を作成してください。",
        ]
    )
    body = "\n".join(body_lines)
    quoted_title = json.dumps(pr_title, ensure_ascii=False)
    commands = [
        f"cd {workspace}",
        f"git checkout -b {pr_branch}",
        "git add " + " ".join(json.dumps(name) for name in files),
        f"git commit -m {quoted_title}",
        f"git push -u origin {pr_branch}",
        f"gh pr create --base {base} --head {pr_branch} --title {quoted_title} --body-file -",
    ]
    return {
        "workspace": str(workspace),
        "base": base,
        "branch": pr_branch,
        "title": pr_title,
        "body": body,
        "commands": commands,
        "executed": False,
        "requires_user_approval": True,
    }


def latest_log_entry(log_file: Path, workspace: Path) -> dict | None:
    """coding_agent.jsonl から指定ワークスペースの最新結果を読む。"""
    if not log_file.is_file():
        return None
    target = str(workspace.expanduser().resolve())
    try:
        lines = log_file.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(entry, dict):
            continue
        entry_workspace = entry.get("workspace")
        if not isinstance(entry_workspace, str):
            continue
        try:
            candidate = str(Path(entry_workspace).expanduser().resolve())
        except OSError:
            continue
        if candidate == target:
            return entry
    return None
