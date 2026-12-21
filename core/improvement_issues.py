"""失敗パターンから GitHub Issue の下書きを生成する読み取り専用処理。"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime

from core.config import Settings
from core.failure_patterns import detect_failure_patterns

GITHUB_CREATION_ENABLED = False

TEMPLATES: dict[str, dict] = {
    "repeated_tool_call": {
        "title": "同一 Tool 呼び出しの反復を抑止する",
        "reproduction": [
            "同じ引数・同じ Tool を短い間隔で繰り返し呼び出した実行トレース",
            "duplicate_call / duplicate_invalid_call / repeated_fix が記録された実行",
        ],
        "cause": "Tool 呼び出し前の重複確認や、失敗後の再計画が不十分な可能性がある。",
        "improvement": (
            "同一 Tool・同一引数の再実行を拒否し、失敗時は代替手段または完了応答へ"
            "切り替えるガードとプロンプト指示を追加する。"
        ),
        "acceptance": [
            "同一 trace 内の反復呼び出しが減少している",
            "重複呼び出しエラー時に再実行せず、次の行動へ遷移する",
            "既存の Tool 安全性・承認ルールを緩和しない",
        ],
    },
    "final_tool_misuse": {
        "title": "final の Tool 誤用を防止する",
        "reproduction": [
            "終了応答 final を Tool 名として呼び出した実行トレース",
            "final を未登録 Tool として扱ったエラーログ",
        ],
        "cause": "終了応答と Tool 呼び出しのスキーマ案内が混同されている可能性がある。",
        "improvement": (
            "final は Tool ではないことを明示し、Tool 呼び出しとして受信した場合に"
            "安全に終了応答へ正規化する。"
        ),
        "acceptance": [
            "final が Tool として実行されない",
            "final の誤用が検出され、終了応答または再指示へ正規化される",
            "既存の Tool 呼び出しテストが回帰しない",
        ],
    },
    "api_compatibility_violation": {
        "title": "公開 API 互換性違反を防止する",
        "reproduction": [
            "完了検証で api_compatible=false が記録された実行",
            "公開 API の互換性違反でタスクが未完了になった実行",
        ],
        "cause": "既存の公開 API 契約を変更する編集が、完了検証前に検出されていない可能性がある。",
        "improvement": (
            "公開 API の互換性チェックを編集直後にも実行し、違反時は不足条件を"
            "修正プロンプトへ返す。"
        ),
        "acceptance": [
            "公開 API 互換性違反が完了前に検出される",
            "互換性を保った修正後は既存テストも成功する",
            "公開 API の意図的な変更は明示的な要件なしに許可されない",
        ],
    },
    "max_steps_reached": {
        "title": "max_steps 到達を削減する",
        "reproduction": [
            "STEP_LIMIT_REACHED が記録された実行トレース",
            "max_steps を失敗分類として記録した Failure Learning レコード",
        ],
        "cause": "探索・再計画・修正の反復が多く、ステップ予算内で完了できていない可能性がある。",
        "improvement": (
            "進捗チェックポイントと再計画を強化し、残りステップに応じて探索を絞り"
            "最小の修正で完了できるようにする。"
        ),
        "acceptance": [
            "max_steps 到達率が改善前より低下する",
            "同一条件の Benchmark でタスク成功率が悪化しない",
            "ステップ上限と安全ルールは維持される",
        ],
    },
    "completion_without_file_edit": {
        "title": "ファイル未編集の完了を防止する",
        "reproduction": [
            "files_changed_count=0 で TASK_COMPLETED になった実行",
            "変更が必要なタスクでワークスペース差分がない実行",
        ],
        "cause": "完了検証の変更必須判定またはタスク要件の抽出が不十分な可能性がある。",
        "improvement": (
            "変更が必要なタスクではファイル差分を必須とし、未編集の完了を拒否して"
            "不足条件を返す。"
        ),
        "acceptance": [
            "変更が必要なタスクはファイル未編集で完了できない",
            "変更不要なタスクの完了は引き続き許可される",
            "完了拒否時に不足条件が安全に記録される",
        ],
    },
    "test_failure_incomplete_fix": {
        "title": "テスト失敗後の修正未完了を削減する",
        "reproduction": [
            "テスト失敗後に修正を試みたが、最終テストが成功せず終了した実行",
            "test_failure / fix_limit の失敗レコード",
        ],
        "cause": "テスト失敗の原因分析から修正・再テストまでのループが途中で終了している可能性がある。",
        "improvement": (
            "最新の失敗テストと修正履歴を整理し、未修正の失敗だけを対象に"
            "再テストまで完了するよう修正ループを改善する。"
        ),
        "acceptance": [
            "テスト失敗後の未完了修正が減少する",
            "修正後に必ず対象テストを再実行する",
            "テスト改変による成功扱いを防止する",
        ],
    },
}


def _priority(pattern: dict) -> str:
    severity = str(pattern.get("severity") or "medium")
    count = int(pattern.get("count") or 0)
    if severity == "high":
        return "high"
    if severity == "medium" and count >= 3:
        return "high"
    if severity in {"medium", "low"}:
        return severity
    return "medium"


def _fingerprint(pattern_id: str) -> str:
    return hashlib.sha256(f"improvement:{pattern_id}".encode()).hexdigest()[:16]


def _existing_keys(existing_issues: list[dict] | None) -> dict[str, list[str]]:
    keys: dict[str, list[str]] = {"pattern": [], "fingerprint": [], "title": []}
    for index, item in enumerate(existing_issues or []):
        if not isinstance(item, dict):
            continue
        identity = str(
            item.get("number")
            or item.get("id")
            or item.get("url")
            or f"existing-{index + 1}"
        )
        pattern_id = str(item.get("pattern_id") or item.get("source_pattern_id") or "")
        fingerprint = str(item.get("fingerprint") or "")
        title = str(item.get("title") or "").strip().lower()
        if pattern_id:
            keys["pattern"].append(f"{pattern_id}\t{identity}")
        if fingerprint:
            keys["fingerprint"].append(f"{fingerprint}\t{identity}")
        if title:
            keys["title"].append(f"{title}\t{identity}")
    return keys


def _find_duplicate(
    issue: dict,
    existing: list[dict] | None,
    keys: dict[str, list[str]],
) -> dict | None:
    pattern_id = str(issue.get("pattern_id") or "")
    fingerprint = str(issue.get("fingerprint") or "")
    title = str(issue.get("title") or "").strip().lower()
    matches: list[tuple[str, str]] = []
    for value in keys.get("pattern", []):
        key, identity = value.split("\t", 1)
        if key == pattern_id:
            matches.append((identity, "pattern_id"))
    for value in keys.get("fingerprint", []):
        key, identity = value.split("\t", 1)
        if key == fingerprint:
            matches.append((identity, "fingerprint"))
    for value in keys.get("title", []):
        key, identity = value.split("\t", 1)
        if key == title:
            matches.append((identity, "title"))
    if not matches:
        for index, item in enumerate(existing or []):
            if not isinstance(item, dict):
                continue
            if str(item.get("pattern_id") or "") == pattern_id:
                identity = str(
                    item.get("number") or item.get("id") or f"existing-{index + 1}"
                )
                matches.append((identity, "pattern_id"))
                break
    if not matches:
        return None
    identity, reason = matches[0]
    return {
        "draft_id": issue["id"],
        "pattern_id": issue.get("pattern_id"),
        "existing_issue": identity,
        "reason": reason,
    }


def generate_improvement_issues(
    settings: Settings,
    *,
    window_days: int | None = None,
    existing_issues: list[dict] | None = None,
    now: datetime | None = None,
) -> dict:
    """失敗パターンから Issue 下書きを生成する。GitHub へは自動作成しない。"""
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    patterns = detect_failure_patterns(
        settings, window_days=window_days, now=moment
    )
    existing = list(existing_issues or [])
    keys = _existing_keys(existing)
    issues: list[dict] = []
    duplicates: list[dict] = []
    for pattern in patterns.get("patterns") or []:
        pattern_id = str(pattern.get("id") or "")
        template = TEMPLATES.get(pattern_id, {})
        title = template.get("title") or f"改善: {pattern.get('title')}"
        count = int(pattern.get("count") or 0)
        issue = {
            "id": f"improvement-{pattern_id.replace('_', '-')}",
            "pattern_id": pattern_id,
            "fingerprint": _fingerprint(pattern_id),
            "title": title,
            "priority": _priority(pattern),
            "priority_reason": (
                f"severity={pattern.get('severity')}, occurrences={count}"
            ),
            "overview": f"{pattern.get('description')} 発生回数: {count} 件。",
            "occurrence_count": count,
            "trace_ids": list(pattern.get("trace_ids") or []),
            "trace_ids_truncated": bool(pattern.get("trace_ids_truncated")),
            "reproduction_conditions": list(template.get("reproduction") or []),
            "suspected_cause": template.get("cause") or "実行トレースの詳細確認が必要。",
            "proposed_improvement": template.get("improvement")
            or "失敗パターンを解消する最小の改善を検討する。",
            "acceptance_criteria": list(template.get("acceptance") or []),
            "source": {
                "category": pattern.get("category"),
                "severity": pattern.get("severity"),
                "examples": list(pattern.get("examples") or []),
            },
            "draft_only": True,
            "is_duplicate": False,
            "duplicate_of": None,
        }
        duplicate = _find_duplicate(issue, existing, keys)
        if duplicate is not None:
            issue["is_duplicate"] = True
            issue["duplicate_of"] = duplicate["existing_issue"]
            duplicates.append(duplicate)
        issues.append(issue)
    return {
        "generated_at": moment.isoformat(),
        "window_days": window_days,
        "read_only": True,
        "draft_only": True,
        "github_creation_enabled": GITHUB_CREATION_ENABLED,
        "safety": {
            "auto_create": False,
            "reason": "重複検出と安全確認が完了するまで GitHub Issue を自動作成しない",
            "creates_external_side_effects": False,
        },
        "patterns_scanned": len(patterns.get("patterns") or []),
        "issue_count": len(issues),
        "unique_issue_count": sum(1 for item in issues if not item["is_duplicate"]),
        "duplicate_count": len(duplicates),
        "duplicates": duplicates,
        "issues": issues,
        "traces_scanned": patterns.get("traces_scanned", 0),
        "failure_records_scanned": patterns.get("failure_records_scanned", 0),
    }
