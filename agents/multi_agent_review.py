"""Multi-Agent Review（決定論的レビュー）。

既存の Agent Role Registry を再利用し、コード差分と実際のテスト結果から
役職ごとの評価・根拠・懸念・代替案・推奨判断を生成する。
LLM・外部 API・DB 書き込みは行わない。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from core.agent_roles import get_role, validate_opinion

BASE_ROLES = ("product_manager", "cto", "software_engineer", "qa_engineer")
IMPORTANT_ROLES = ("security_engineer", "devops_engineer")
ALL_REVIEW_ROLES = BASE_ROLES + IMPORTANT_ROLES

RECOMMENDATIONS = (
    "approve",
    "approve_with_comments",
    "request_changes",
    "needs_user_approval",
)
DECISION_LABELS = {
    "approve": "承認",
    "approve_with_comments": "条件付き承認",
    "request_changes": "要修正",
    "needs_user_approval": "ユーザー承認が必要",
}

IMPORTANT_PATH_MARKERS = (
    "auth",
    "security",
    "secret",
    ".env",
    "credential",
    "token",
    ".github/",
    "workflow",
    "dockerfile",
    "compose",
    "pyproject.toml",
    "requirements",
    "package.json",
    "migration",
    "settings",
)
IMPORTANT_CONTENT_MARKERS = (
    "password",
    "secret",
    "api_key",
    "apikey",
    "credential",
    "0.0.0.0",
    "allow_origins",
    "shell=true",
    "os.system",
    "eval(",
    "exec(",
    "pickle.loads",
    "chmod 777",
    "rm -rf",
)
RISKY_PATTERNS = (
    (re.compile(r"\bshell\s*=\s*True\b"), "シェル実行が追加されている"),
    (re.compile(r"\bos\.system\s*\("), "任意コマンド実行が追加されている"),
    (re.compile(r"\b(?:eval|exec)\s*\("), "動的コード実行が追加されている"),
    (re.compile(r"\bpickle\.loads\s*\("), "安全でない復元処理が追加されている"),
    (re.compile(r"chmod\s+777"), "過剰な権限変更が追加されている"),
    (re.compile(r"rm\s+-rf"), "再帰的な強制削除が追加されている"),
    (re.compile(r"0\.0\.0\.0"), "全インターフェースへのバインドが追加されている"),
    (
        re.compile(r"allow_origins\s*=\s*\[[^\]]*[\"']\*[\"']"),
        "CORS にワイルドカードが追加されている",
    ),
    (
        re.compile(
            r"(?i)\b(password|secret|api[_-]?key|access[_-]?token|private[_-]?key)"
            r"\s*=\s*[\"'][^\"']+[\"']"
        ),
        "秘密情報らしき値のハードコードが追加されている",
    ),
)

TEST_PASSED_RE = re.compile(r"(\d+)\s+passed\b", re.IGNORECASE)
TEST_FAILED_RE = re.compile(r"(\d+)\s+(?:failed|failure)", re.IGNORECASE)
TEST_ERROR_RE = re.compile(r"(\d+)\s+errors?\b", re.IGNORECASE)


class ReviewError(Exception):
    """レビュー入力の検証失敗。"""


@dataclass
class ChangedFile:
    path: str
    additions: int = 0
    deletions: int = 0
    added_lines: list[str] = field(default_factory=list)
    removed_lines: list[str] = field(default_factory=list)
    deleted: bool = False
    added: bool = False


@dataclass(frozen=True)
class TestResults:
    passed: int = 0
    failed: int = 0
    errors: int = 0
    passed_override: int | None = None
    failed_override: int | None = None
    errors_override: int | None = None

    @property
    def total(self) -> int:
        return self.passed + self.failed + self.errors

    @property
    def has_evidence(self) -> bool:
        return self.total > 0


@dataclass(frozen=True)
class RoleReview:
    role: str
    role_name: str
    evaluation: str
    rationale: str
    concerns: tuple[str, ...]
    alternatives: tuple[str, ...]
    recommendation: str
    confidence: float
    risk: str
    requires_user_approval: bool
    focus: tuple[str, ...]
    opinion: dict

    def to_dict(self) -> dict:
        return {
            "role": self.role,
            "role_name": self.role_name,
            "evaluation": self.evaluation,
            "rationale": self.rationale,
            "concerns": list(self.concerns),
            "alternatives": list(self.alternatives),
            "recommendation": self.recommendation,
            "confidence": self.confidence,
            "risk": self.risk,
            "requires_user_approval": self.requires_user_approval,
            "focus": list(self.focus),
            "opinion": self.opinion,
        }


@dataclass
class ReviewResult:
    important: bool
    roles: tuple[str, ...]
    reviews: list[RoleReview]
    decision: str
    requires_user_approval: bool
    summary: str
    changed_files: list[str]
    additions: int
    deletions: int
    tests: TestResults

    def to_dict(self) -> dict:
        return {
            "important": self.important,
            "roles": list(self.roles),
            "reviews": [review.to_dict() for review in self.reviews],
            "decision": self.decision,
            "decision_label": DECISION_LABELS[self.decision],
            "requires_user_approval": self.requires_user_approval,
            "summary": self.summary,
            "diff": {
                "changed_files": list(self.changed_files),
                "additions": self.additions,
                "deletions": self.deletions,
            },
            "tests": {
                "passed": self.tests.passed,
                "failed": self.tests.failed,
                "errors": self.tests.errors,
                "has_evidence": self.tests.has_evidence,
            },
        }


def parse_test_results(
    text: str = "",
    *,
    passed: int | None = None,
    failed: int | None = None,
    errors: int | None = None,
) -> TestResults:
    parsed_passed = sum(int(m) for m in TEST_PASSED_RE.findall(text))
    parsed_failed = sum(int(m) for m in TEST_FAILED_RE.findall(text))
    parsed_errors = sum(int(m) for m in TEST_ERROR_RE.findall(text))
    return TestResults(
        passed=passed if passed is not None else parsed_passed,
        failed=failed if failed is not None else parsed_failed,
        errors=errors if errors is not None else parsed_errors,
        passed_override=passed,
        failed_override=failed,
        errors_override=errors,
    )


def _parse_diff(diff: str) -> list[ChangedFile]:
    files: dict[str, ChangedFile] = {}
    chunks = re.split(r"(?m)^diff --git ", diff)
    if len(chunks) == 1:
        chunks = ["single\n" + diff]
    for chunk in chunks[1:]:
        lines = chunk.splitlines()
        first = lines[0] if lines else ""
        match = re.match(r"a/(.+?) b/(.+)$", first)
        fallback_path = match.group(2) if match else None
        current: ChangedFile | None = None
        pending_added = False
        for line in lines[1:]:
            if line.startswith("+++ "):
                target = line[4:].strip()
                if target == "/dev/null":
                    if current is not None:
                        current.deleted = True
                else:
                    path = target[2:] if target.startswith("b/") else target
                    if current is None or current.path != path:
                        current = files.setdefault(path, ChangedFile(path=path))
                    if pending_added:
                        current.added = True
                        pending_added = False
            elif line.startswith("--- "):
                source = line[4:].strip()
                if source == "/dev/null":
                    pending_added = True
                else:
                    path = source[2:] if source.startswith("a/") else source
                    current = files.setdefault(path, ChangedFile(path=path))
            elif current is not None and line.startswith("+") and not line.startswith("+++"):
                current.additions += 1
                current.added_lines.append(line[1:])
            elif current is not None and line.startswith("-") and not line.startswith("---"):
                current.deletions += 1
                current.removed_lines.append(line[1:])
        if current is None and fallback_path:
            current = files.setdefault(fallback_path, ChangedFile(path=fallback_path))
    return list(files.values())


def _is_test_path(path: str) -> bool:
    lowered = path.lower()
    name = lowered.rsplit("/", 1)[-1]
    return (
        "/tests/" in f"/{lowered}"
        or lowered.startswith("tests/")
        or "test_" in name
        or "_test." in name
        or ".test." in name
        or ".spec." in name
    )


def _is_docs_path(path: str) -> bool:
    lowered = path.lower()
    return lowered.startswith("docs/") or lowered.endswith(".md") or lowered.endswith(".rst")


def _is_dependency_path(path: str) -> bool:
    lowered = path.lower()
    name = lowered.rsplit("/", 1)[-1]
    return name in {
        "requirements.txt",
        "requirements-dev.txt",
        "pyproject.toml",
        "package.json",
        "package-lock.json",
        "poetry.lock",
        "uv.lock",
    } or lowered.endswith("requirements.txt")


def _is_docker_or_ci_path(path: str) -> bool:
    lowered = path.lower()
    name = lowered.rsplit("/", 1)[-1]
    return (
        name in {"dockerfile", "docker-compose.yml", "compose.yaml", "compose.yml"}
        or lowered.startswith(".github/")
        or name.endswith(".dockerfile")
    )


def _diff_signals(diff: str) -> dict:
    files = _parse_diff(diff)
    if not files:
        raise ReviewError("差分から変更ファイルを読み取れませんでした")
    paths = [item.path for item in files]
    added_text = [line for item in files for line in item.added_lines]
    code_added_text = [
        line
        for item in files
        if not _is_test_path(item.path) and not _is_docs_path(item.path)
        for line in item.added_lines
    ]
    lowered_paths = [path.lower() for path in paths]
    risky = [
        message
        for pattern, message in RISKY_PATTERNS
        if any(pattern.search(line) for line in code_added_text)
    ]
    deleted_paths = [item.path for item in files if item.deleted]
    important = (
        bool(risky)
        or bool(deleted_paths)
        or any(
            marker in path for path in lowered_paths for marker in IMPORTANT_PATH_MARKERS
        )
        or any(
            marker in line.lower()
            for line in code_added_text
            for marker in IMPORTANT_CONTENT_MARKERS
        )
    )
    return {
        "files": files,
        "paths": paths,
        "added_text": added_text,
        "code_added_text": code_added_text,
        "risky": risky,
        "important": important,
        "test_paths": [path for path in paths if _is_test_path(path)],
        "doc_paths": [path for path in paths if _is_docs_path(path)],
        "dependency_paths": [path for path in paths if _is_dependency_path(path)],
        "docker_ci_paths": [path for path in paths if _is_docker_or_ci_path(path)],
        "deleted_paths": deleted_paths,
        "additions": sum(item.additions for item in files),
        "deletions": sum(item.deletions for item in files),
    }


def _auth_or_secret_change(signals: dict) -> bool:
    markers = ("auth", "security", "secret", "credential", "token", ".env")
    return any(
        marker in path.lower() for path in signals["paths"] for marker in markers
    ) or any("secret" in message.lower() or "秘密情報" in message for message in signals["risky"])


def _make_review(
    role_key: str,
    *,
    evaluation: str,
    rationale: str,
    concerns: list[str],
    alternatives: list[str],
    recommendation: str,
    confidence: float,
    risk: str,
    requires_user_approval: bool,
) -> RoleReview:
    if recommendation not in RECOMMENDATIONS:
        raise ReviewError(f"未定義の推奨判断です: {recommendation}")
    role = get_role(role_key)
    payload = {
        "role": role.key,
        "opinion": evaluation,
        "concerns": concerns,
        "alternatives": alternatives,
        "rationale": rationale,
        "confidence": round(max(0.0, min(1.0, confidence)), 2),
        "risk": risk,
        "requires_user_approval": requires_user_approval,
    }
    opinion = validate_opinion(role.key, payload)
    return RoleReview(
        role=role.key,
        role_name=role.name,
        evaluation=evaluation,
        rationale=rationale,
        concerns=tuple(concerns),
        alternatives=tuple(alternatives),
        recommendation=recommendation,
        confidence=payload["confidence"],
        risk=risk,
        requires_user_approval=requires_user_approval,
        focus=tuple(role.review_focus),
        opinion=opinion,
    )


def _common_facts(signals: dict, tests: TestResults) -> dict:
    return {
        "changed_count": len(signals["paths"]),
        "test_changed": bool(signals["test_paths"]),
        "doc_changed": bool(signals["doc_paths"]),
        "code_changed": any(
            not _is_test_path(path) and not _is_docs_path(path)
            for path in signals["paths"]
        ),
        "tests": tests,
        "large": signals["additions"] + signals["deletions"] > 400,
        "deleted": bool(signals["deleted_paths"]),
        "tests_failed": tests.failed > 0 or tests.errors > 0,
        "evidence": tests.has_evidence,
    }


def _tests_fact(tests: TestResults) -> str:
    if not tests.has_evidence:
        return "テスト結果が未提供"
    return f"{tests.passed} passed / {tests.failed} failed / {tests.errors} errors"


def _product_manager(signals: dict, tests: TestResults) -> RoleReview:
    facts = _common_facts(signals, tests)
    concerns: list[str] = []
    alternatives: list[str] = []
    if not facts["evidence"]:
        concerns.append("受け入れ条件を検証するテスト結果が未提供")
        alternatives.append("実際のテストログを添付して再レビューする")
    if facts["tests_failed"]:
        concerns.append("テスト失敗があり受け入れ基準を満たしていない")
        alternatives.append("失敗テストを修正してから再提出する")
    if facts["code_changed"] and not facts["doc_changed"]:
        concerns.append("ユーザー向け変更の説明が文書化されていない")
        alternatives.append("README または docs に変更内容と利用手順を追記する")
    if facts["large"]:
        concerns.append("変更が大きく受け入れ確認の範囲が広い")
        alternatives.append("機能単位の小さな PR に分割する")
    if not alternatives:
        alternatives.append("受け入れ基準を Issue に明記したまま進める")
    if facts["tests_failed"] or not facts["evidence"]:
        recommendation = "request_changes"
        evaluation = "要修正"
        risk = "medium" if facts["evidence"] else "medium"
        confidence = 0.85
    elif concerns:
        recommendation = "approve_with_comments"
        evaluation = "条件付き承認"
        risk = "low"
        confidence = 0.8
    else:
        recommendation = "approve"
        evaluation = "承認"
        risk = "low"
        confidence = 0.85
    rationale = (
        f"差分 {facts['changed_count']} ファイル、テストは {_tests_fact(tests)}。"
        f"ドキュメント変更={facts['doc_changed']}。"
    )
    return _make_review(
        "product_manager",
        evaluation=evaluation,
        rationale=rationale,
        concerns=concerns,
        alternatives=alternatives,
        recommendation=recommendation,
        confidence=confidence,
        risk=risk,
        requires_user_approval=False,
    )


def _cto(signals: dict, tests: TestResults) -> RoleReview:
    facts = _common_facts(signals, tests)
    concerns: list[str] = []
    alternatives: list[str] = []
    if facts["large"]:
        concerns.append("差分が大きく設計レビューの負荷が高い")
        alternatives.append("PR を責務ごとに分割して段階的に統合する")
    if facts["code_changed"] and not facts["test_changed"]:
        concerns.append("コード変更に対するテスト追加がない")
        alternatives.append("既存テストに回帰ケースを追加する")
    if signals["dependency_paths"]:
        concerns.append("依存関係の変更がある")
        alternatives.append("ロックファイルとライセンスを確認し、影響範囲を分離する")
    if facts["deleted"]:
        concerns.append("ファイル削除を含み既存利用箇所への影響確認が必要")
        alternatives.append("削除前に参照箇所を検索し、段階的に非推奨化する")
    if not alternatives:
        alternatives.append("既存アーキテクチャと Skill Registry の再利用を維持する")
    if facts["tests_failed"]:
        recommendation = "request_changes"
        evaluation = "要修正"
        risk = "medium"
        confidence = 0.9
    elif not facts["evidence"]:
        recommendation = "request_changes"
        evaluation = "要修正"
        risk = "medium"
        confidence = 0.8
    elif concerns:
        recommendation = "approve_with_comments"
        evaluation = "条件付き承認"
        risk = "low"
        confidence = 0.8
    else:
        recommendation = "approve"
        evaluation = "承認"
        risk = "low"
        confidence = 0.85
    rationale = (
        f"変更 {facts['changed_count']} ファイル、追加 {signals['additions']} / 削除 "
        f"{signals['deletions']} 行。テスト={_tests_fact(tests)}。"
    )
    return _make_review(
        "cto",
        evaluation=evaluation,
        rationale=rationale,
        concerns=concerns,
        alternatives=alternatives,
        recommendation=recommendation,
        confidence=confidence,
        risk=risk,
        requires_user_approval=False,
    )


def _software_engineer(signals: dict, tests: TestResults) -> RoleReview:
    facts = _common_facts(signals, tests)
    concerns: list[str] = []
    alternatives: list[str] = []
    if facts["tests_failed"]:
        concerns.append("テスト失敗が残っている")
        alternatives.append("失敗を再現する最小テストを追加してから修正する")
    if facts["code_changed"] and not facts["test_changed"]:
        concerns.append("回帰防止のテストが追加されていない")
        alternatives.append("変更した関数・API の正常系と異常系をテストする")
    if facts["large"]:
        concerns.append("変更行数が多くレビューとロールバックが難しい")
        alternatives.append("変更を小さく分割し、テストを各 PR に含める")
    if facts["deleted"]:
        concerns.append("削除変更による互換性・回帰リスクがある")
        alternatives.append("参照確認と移行手順を追加する")
    if not alternatives:
        alternatives.append("既存のテストと互換性を維持し、最小変更にとどめる")
    if facts["tests_failed"]:
        recommendation = "request_changes"
        evaluation = "要修正"
        risk = "medium"
        confidence = 0.9
    elif not facts["evidence"]:
        recommendation = "request_changes"
        evaluation = "要修正"
        risk = "medium"
        confidence = 0.8
    elif concerns:
        recommendation = "approve_with_comments"
        evaluation = "条件付き承認"
        risk = "low"
        confidence = 0.8
    else:
        recommendation = "approve"
        evaluation = "承認"
        risk = "low"
        confidence = 0.85
    rationale = (
        f"コード変更={facts['code_changed']}、テスト変更={facts['test_changed']}、"
        f"差分 {signals['additions']}+/{signals['deletions']}-、テストは {_tests_fact(tests)}。"
    )
    return _make_review(
        "software_engineer",
        evaluation=evaluation,
        rationale=rationale,
        concerns=concerns,
        alternatives=alternatives,
        recommendation=recommendation,
        confidence=confidence,
        risk=risk,
        requires_user_approval=False,
    )


def _qa_engineer(signals: dict, tests: TestResults) -> RoleReview:
    facts = _common_facts(signals, tests)
    concerns: list[str] = []
    alternatives: list[str] = []
    if not facts["evidence"]:
        concerns.append("テスト結果が未提供で合否判断の根拠がない")
        alternatives.append("pytest / npm test 等の実際の実行ログを添付する")
    if facts["tests_failed"]:
        concerns.append(f"テスト失敗がある（{tests.failed} failed / {tests.errors} errors）")
        alternatives.append("失敗テストの原因を修正し、再実行結果を添付する")
    if facts["code_changed"] and not facts["test_changed"]:
        concerns.append("コード変更に対するテストファイルの変更がない")
        alternatives.append("境界条件と失敗系のテストを追加する")
    if not alternatives:
        alternatives.append("テスト結果と差分をセットで記録する")
    if facts["tests_failed"] or not facts["evidence"]:
        recommendation = "request_changes"
        evaluation = "要修正"
        risk = "medium"
        confidence = 0.95 if facts["evidence"] else 0.85
    elif concerns:
        recommendation = "approve_with_comments"
        evaluation = "条件付き承認"
        risk = "low"
        confidence = 0.8
    else:
        recommendation = "approve"
        evaluation = "承認"
        risk = "low"
        confidence = 0.9
    rationale = (
        f"テスト結果: {_tests_fact(tests)}。"
        f"テスト変更={facts['test_changed']}、コード変更={facts['code_changed']}。"
    )
    return _make_review(
        "qa_engineer",
        evaluation=evaluation,
        rationale=rationale,
        concerns=concerns,
        alternatives=alternatives,
        recommendation=recommendation,
        confidence=confidence,
        risk=risk,
        requires_user_approval=False,
    )


def _security_engineer(signals: dict, tests: TestResults) -> RoleReview:
    facts = _common_facts(signals, tests)
    concerns = list(signals["risky"])
    alternatives: list[str] = []
    requires_approval = False
    if _auth_or_secret_change(signals):
        concerns.append("認証・認可・秘密情報に関わる変更を含む")
        requires_approval = True
        alternatives.append("変更を分離し、ユーザー承認と監査記録を経由する")
    if signals["deleted_paths"]:
        concerns.append(f"ファイル削除を含む（{len(signals['deleted_paths'])} 件）")
        requires_approval = True
        alternatives.append("削除を別 PR に分け、復旧手順を用意する")
    if signals["risky"]:
        requires_approval = True
        alternatives.append("危険なパターンを除去するか、環境変数・最小権限へ置き換える")
    if facts["tests_failed"] or not facts["evidence"]:
        concerns.append("安全変更を検証するテスト結果が不十分")
        alternatives.append("失敗時・権限・境界条件のテストを追加する")
    if not alternatives:
        alternatives.append("外部送信・認証変更・破壊的操作がないことを維持する")
    if requires_approval:
        recommendation = "needs_user_approval"
        evaluation = "要承認"
        risk = "high" if signals["risky"] else "medium"
        confidence = 0.9
    elif facts["tests_failed"] or not facts["evidence"]:
        recommendation = "request_changes"
        evaluation = "要修正"
        risk = "medium"
        confidence = 0.8
    elif concerns:
        recommendation = "approve_with_comments"
        evaluation = "条件付き承認"
        risk = "low"
        confidence = 0.8
    else:
        recommendation = "approve"
        evaluation = "承認"
        risk = "low"
        confidence = 0.85
    rationale = (
        f"危険パターン {len(signals['risky'])} 件、削除 {len(signals['deleted_paths'])} 件、"
        f"認証・秘密情報関連={_auth_or_secret_change(signals)}。"
    )
    return _make_review(
        "security_engineer",
        evaluation=evaluation,
        rationale=rationale,
        concerns=concerns,
        alternatives=alternatives,
        recommendation=recommendation,
        confidence=confidence,
        risk=risk,
        requires_user_approval=requires_approval,
    )


def _devops_engineer(signals: dict, tests: TestResults) -> RoleReview:
    facts = _common_facts(signals, tests)
    concerns: list[str] = []
    alternatives: list[str] = []
    if signals["docker_ci_paths"]:
        concerns.append("Docker / CI 設定の変更があり、ビルドと起動確認が必要")
        alternatives.append("CI で docker compose config / build / smoke test を実行する")
    if signals["dependency_paths"]:
        concerns.append("依存関係の変更があり、再現性と脆弱性確認が必要")
        alternatives.append("ロックファイルを更新し、依存更新を分離する")
    if facts["tests_failed"]:
        concerns.append("CI の品質ゲートが失敗する")
        alternatives.append("テスト失敗を修正してから再実行する")
    if not facts["evidence"]:
        concerns.append("CI 相当のテスト結果が未提供")
        alternatives.append("CI と同じコマンドのテストログを添付する")
    if not alternatives:
        alternatives.append("既存の CI 品質ゲートとロールバック手順を維持する")
    if facts["tests_failed"] or not facts["evidence"]:
        recommendation = "request_changes"
        evaluation = "要修正"
        risk = "medium"
        confidence = 0.85
    elif concerns:
        recommendation = "approve_with_comments"
        evaluation = "条件付き承認"
        risk = "medium"
        confidence = 0.8
    else:
        recommendation = "approve"
        evaluation = "承認"
        risk = "low"
        confidence = 0.85
    rationale = (
        f"Docker/CI 変更={len(signals['docker_ci_paths'])} 件、"
        f"依存変更={len(signals['dependency_paths'])} 件、テストは {_tests_fact(tests)}。"
    )
    return _make_review(
        "devops_engineer",
        evaluation=evaluation,
        rationale=rationale,
        concerns=concerns,
        alternatives=alternatives,
        recommendation=recommendation,
        confidence=confidence,
        risk=risk,
        requires_user_approval=False,
    )


ROLE_BUILDERS = {
    "product_manager": _product_manager,
    "cto": _cto,
    "software_engineer": _software_engineer,
    "qa_engineer": _qa_engineer,
    "security_engineer": _security_engineer,
    "devops_engineer": _devops_engineer,
}


def review_change(
    diff: str,
    test_log: str = "",
    *,
    important: bool = False,
    tests_passed: int | None = None,
    tests_failed: int | None = None,
    tests_errors: int | None = None,
) -> ReviewResult:
    if not diff or not diff.strip():
        raise ReviewError("diff が空です")
    signals = _diff_signals(diff)
    tests = parse_test_results(
        test_log,
        passed=tests_passed,
        failed=tests_failed,
        errors=tests_errors,
    )
    include_security = important or signals["important"]
    roles = BASE_ROLES + (IMPORTANT_ROLES if include_security else ())
    reviews = [ROLE_BUILDERS[role](signals, tests) for role in roles]

    requires_approval = any(review.requires_user_approval for review in reviews)
    if requires_approval:
        decision = "needs_user_approval"
    elif any(review.recommendation == "request_changes" for review in reviews):
        decision = "request_changes"
    elif any(review.recommendation == "approve_with_comments" for review in reviews):
        decision = "approve_with_comments"
    else:
        decision = "approve"

    counts = {key: 0 for key in RECOMMENDATIONS}
    for review in reviews:
        counts[review.recommendation] += 1
    summary = (
        f"判定: {DECISION_LABELS[decision]}。"
        f"参加 {len(roles)} 役職（重要変更={include_security}）、"
        f"テスト {_tests_fact(tests)}。"
        f"推奨内訳: 承認 {counts['approve']} / 条件付き {counts['approve_with_comments']} / "
        f"要修正 {counts['request_changes']} / 要承認 {counts['needs_user_approval']}。"
    )
    return ReviewResult(
        important=include_security,
        roles=tuple(roles),
        reviews=reviews,
        decision=decision,
        requires_user_approval=requires_approval,
        summary=summary,
        changed_files=list(signals["paths"]),
        additions=signals["additions"],
        deletions=signals["deletions"],
        tests=tests,
    )
