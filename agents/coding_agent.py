"""Coding Agent の dry-run オーケストレーション。

Issue/タスクからブランチ作成、パッチ適用、テスト、PR 手順の提示までを扱う。
v1 はコード生成を行わず、ユーザー提供の unified diff を適用する。
commit / push / PR 作成 / merge / force-push / 削除は自動実行しない。
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
import shutil
import subprocess
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from agents.agent_company import DesignError, build_design_review

DEFAULT_BASE = "main"
APPLY_TIMEOUT_SEC = 600
OUTPUT_LIMIT = 12000


class CodingError(Exception):
    """Coding Agent の検証・実行の失敗。"""


@dataclass
class RepoState:
    repo: Path
    branch: str | None
    head: str | None
    clean: bool
    changes: list[str]
    base: str
    base_exists: bool

    def to_dict(self) -> dict:
        return {
            "repo": str(self.repo),
            "branch": self.branch,
            "head": self.head,
            "clean": self.clean,
            "changes": list(self.changes),
            "base": self.base,
            "base_exists": self.base_exists,
        }


@dataclass
class PatchInfo:
    path: str | None
    valid: bool
    files: list[str] = field(default_factory=list)
    additions: int = 0
    deletions: int = 0
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "valid": self.valid,
            "files": list(self.files),
            "additions": self.additions,
            "deletions": self.deletions,
            "errors": list(self.errors),
        }


@dataclass
class Step:
    title: str
    command: list[str] | None
    automatic: bool
    note: str | None = None

    def to_dict(self) -> dict:
        return {
            "title": self.title,
            "command": self.command,
            "automatic": self.automatic,
            "note": self.note,
        }


@dataclass
class CodingPlan:
    task: str
    source: str
    issue: dict | None
    state: RepoState
    branch: str
    patch: PatchInfo | None
    test_command: list[str]
    steps: list[Step]
    warnings: list[str]
    next_commands: list[str]
    ready: bool
    design: dict | None = None
    dry_run: bool = True

    def to_dict(self) -> dict:
        return {
            "task": self.task,
            "source": self.source,
            "issue": self.issue,
            "state": self.state.to_dict(),
            "branch": self.branch,
            "patch": self.patch.to_dict() if self.patch else None,
            "test_command": list(self.test_command),
            "steps": [step.to_dict() for step in self.steps],
            "warnings": list(self.warnings),
            "next_commands": list(self.next_commands),
            "ready": self.ready,
            "design": self.design,
            "dry_run": self.dry_run,
        }


def _run(
    command: list[str],
    *,
    cwd: Path,
    timeout: int = 120,
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            command,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise CodingError(f"コマンドが見つかりません: {command[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise CodingError(f"コマンドがタイムアウトしました: {' '.join(command)}") from exc


def _clip(text: str, limit: int = OUTPUT_LIMIT) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "\n…（省略）"


def resolve_repo(path: str | Path) -> Path:
    target = Path(path).expanduser()
    if not target.exists():
        raise CodingError(f"リポジトリのパスが見つかりません: {target}")
    if not target.is_dir():
        raise CodingError(f"リポジトリのパスがディレクトリではありません: {target}")
    completed = _run(["git", "rev-parse", "--show-toplevel"], cwd=target)
    if completed.returncode != 0:
        detail = _clip(completed.stderr) or "git リポジトリではありません"
        raise CodingError(f"{target}: {detail}")
    return Path(completed.stdout.strip()).resolve()


def read_state(repo: Path, base: str = DEFAULT_BASE) -> RepoState:
    status = _run(["git", "status", "--porcelain"], cwd=repo)
    if status.returncode != 0:
        raise CodingError(f"git status に失敗しました: {_clip(status.stderr)}")
    changes = [line for line in status.stdout.splitlines() if line.strip()]
    branch_result = _run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=repo)
    branch = branch_result.stdout.strip() if branch_result.returncode == 0 else None
    head_result = _run(["git", "rev-parse", "HEAD"], cwd=repo)
    head = head_result.stdout.strip() if head_result.returncode == 0 else None
    base_result = _run(["git", "rev-parse", "--verify", "--quiet", base], cwd=repo)
    return RepoState(
        repo=repo,
        branch=branch,
        head=head,
        clean=not changes,
        changes=changes,
        base=base,
        base_exists=base_result.returncode == 0,
    )


def detect_test_command(repo: Path, override: str | None = None) -> list[str]:
    if override:
        command = shlex.split(override)
        if not command:
            raise CodingError("テストコマンドが空です")
        return command
    if any((repo / name).exists() for name in ("pyproject.toml", "pytest.ini", "tox.ini")):
        return ["python", "-m", "pytest", "-q"]
    if (repo / "tests").is_dir():
        return ["python", "-m", "pytest", "-q"]
    if (repo / "package.json").exists():
        return ["npm", "test"]
    if (repo / "Cargo.toml").exists():
        return ["cargo", "test"]
    if (repo / "go.mod").exists():
        return ["go", "test", "./..."]
    return []


def slugify_task(text: str, *, limit: int = 40) -> str:
    normalized = unicodedata.normalize("NFKC", text).lower()
    pieces = re.findall(r"[a-z0-9]+", normalized)
    slug = "-".join(pieces)[:limit].strip("-")
    if slug:
        return slug
    return "task-" + hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]


def propose_branch(task: str, *, issue_number: int | None = None) -> str:
    slug = slugify_task(task)
    if issue_number is not None:
        return f"feature/{issue_number}-{slug}"
    return f"feature/{slug}"


def validate_branch(branch: str) -> None:
    if not branch or branch.startswith("-") or any(ch.isspace() for ch in branch):
        raise CodingError(f"不正なブランチ名です: {branch}")
    completed = _run(["git", "check-ref-format", "--branch", branch], cwd=Path.cwd())
    if completed.returncode != 0:
        raise CodingError(f"不正なブランチ名です: {branch}")


def _parse_patch(text: str) -> tuple[list[str], int, int]:
    files: set[str] = set()
    additions = 0
    deletions = 0
    for line in text.splitlines():
        if line.startswith("+++ b/"):
            files.add(line[6:].strip())
        elif line.startswith("--- a/"):
            files.add(line[6:].strip())
        elif line.startswith("+") and not line.startswith("+++"):
            additions += 1
        elif line.startswith("-") and not line.startswith("---"):
            deletions += 1
    files.discard("/dev/null")
    return sorted(files), additions, deletions


def _unsafe_patch_path(path: str) -> bool:
    normalized = path.replace("\\", "/")
    if "\x00" in normalized or normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        return True
    parts = normalized.split("/")
    return ".." in parts or ".git" in parts


def validate_patch(repo: Path, patch_path: str | Path) -> PatchInfo:
    path = Path(patch_path).expanduser().resolve()
    if not path.exists():
        return PatchInfo(path=str(path), valid=False, errors=[f"パッチが見つかりません: {path}"])
    if not path.is_file():
        return PatchInfo(path=str(path), valid=False, errors=[f"パッチがファイルではありません: {path}"])
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return PatchInfo(path=str(path), valid=False, errors=["パッチを UTF-8 で読み込めません"])
    files, additions, deletions = _parse_patch(text)
    if not text.strip():
        return PatchInfo(path=str(path), valid=False, errors=["パッチが空です"])
    if not files:
        return PatchInfo(
            path=str(path),
            valid=False,
            files=[],
            additions=additions,
            deletions=deletions,
            errors=["unified diff のファイルヘッダーが見つかりません"],
        )
    unsafe = [file_name for file_name in files if _unsafe_patch_path(file_name)]
    if unsafe:
        return PatchInfo(
            path=str(path),
            valid=False,
            files=files,
            additions=additions,
            deletions=deletions,
            errors=[f"安全でないパスが含まれています: {', '.join(unsafe)}"],
        )
    completed = _run(["git", "apply", "--check", "--", str(path)], cwd=repo)
    errors = []
    if completed.returncode != 0:
        errors.append(_clip(completed.stderr) or "git apply --check に失敗しました")
    return PatchInfo(
        path=str(path),
        valid=completed.returncode == 0,
        files=files,
        additions=additions,
        deletions=deletions,
        errors=errors,
    )


def fetch_issue(repo: Path, number: int) -> dict:
    if number < 1:
        raise CodingError(f"不正な Issue 番号です: {number}")
    if shutil.which("gh") is None:
        raise CodingError("Issue の取得には GitHub CLI（gh）が必要です")
    completed = _run(
        ["gh", "issue", "view", str(number), "--json", "number,title,body,url,labels"],
        cwd=repo,
    )
    if completed.returncode != 0:
        raise CodingError(f"Issue #{number} の取得に失敗しました: {_clip(completed.stderr)}")
    try:
        data = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise CodingError(f"Issue #{number} の応答を解析できません") from exc
    labels = [label.get("name", "") for label in data.get("labels", []) if label.get("name")]
    return {
        "number": int(data.get("number", number)),
        "title": data.get("title", ""),
        "body": data.get("body", ""),
        "url": data.get("url", ""),
        "labels": labels,
    }


def _read_task(task: str | None, task_file: str | None) -> str:
    if task and task_file:
        raise CodingError("--task と --task-file は同時に指定できません")
    if task_file:
        path = Path(task_file).expanduser()
        if not path.exists():
            raise CodingError(f"タスクファイルが見つかりません: {path}")
        try:
            return path.read_text(encoding="utf-8").strip()
        except UnicodeDecodeError as exc:
            raise CodingError(f"タスクファイルを UTF-8 で読み込めません: {path}") from exc
    return (task or "").strip()


def build_plan(
    repo_path: str | Path,
    *,
    task: str | None = None,
    task_file: str | None = None,
    issue_number: int | None = None,
    base: str = DEFAULT_BASE,
    patch_path: str | None = None,
    test_command: str | None = None,
    branch: str | None = None,
    include_design: bool = False,
    fetch_issue_fn=None,
) -> CodingPlan:
    repo = resolve_repo(repo_path)
    supplied_task = _read_task(task, task_file)
    task_text = supplied_task
    if fetch_issue_fn is None:
        fetch_issue_fn = fetch_issue
    issue = fetch_issue_fn(repo, issue_number) if issue_number is not None else None
    if issue is not None:
        if task_text:
            source = f"issue #{issue['number']} + task"
        else:
            source = f"issue #{issue['number']}"
            task_text = f"{issue['title']}\n\n{issue['body']}".strip()
    else:
        source = "task"
    if not task_text:
        raise CodingError("--task / --task-file / --issue のいずれかでタスクを指定してください")

    state = read_state(repo, base)
    branch_source = supplied_task or (issue["title"] if issue else task_text)
    branch_name = branch or propose_branch(branch_source, issue_number=issue_number)
    validate_branch(branch_name)
    patch = validate_patch(repo, patch_path) if patch_path else None
    test = detect_test_command(repo, test_command)
    design = None
    if include_design:
        try:
            design = build_design_review(task_text).to_dict()
        except DesignError as exc:
            raise CodingError(str(exc)) from exc

    warnings: list[str] = []
    if not state.clean:
        warnings.append("worktree に未コミットの変更があります。apply は拒否されます。")
    if not state.base_exists:
        warnings.append(f"base ブランチが見つかりません: {base}")
    if patch is None:
        warnings.append("パッチ未指定です。plan のみ可能で、apply には --patch が必要です。")
    elif not patch.valid:
        warnings.extend(f"パッチ: {error}" for error in patch.errors)
    if not test:
        warnings.append("テストコマンドを検出できませんでした。--test を指定してください。")
    if design is not None and design["requires_user_approval"]:
        warnings.append("Multi-Agent 設計レビューがユーザー承認を要求しています。")

    branch_check = _run(["git", "rev-parse", "--verify", "--quiet", branch_name], cwd=repo)
    if branch_check.returncode == 0:
        warnings.append(f"ブランチが既に存在します: {branch_name}")

    ready = (
        state.clean
        and state.base_exists
        and patch is not None
        and patch.valid
        and bool(test)
        and branch_check.returncode != 0
        and (design is None or not design["requires_user_approval"])
    )

    title = task_text.splitlines()[0].strip()[:72] or "update"
    steps = [
        Step("ブランチ作成", ["git", "switch", "-c", branch_name, base], True),
    ]
    if patch is not None:
        steps.append(Step("パッチ適用", ["git", "apply", patch.path or ""], True))
    if test:
        steps.append(Step("テスト実行", list(test), True))
    steps.extend(
        [
            Step("差分確認", ["git", "diff", "--stat"], True),
            Step("ステージング（手動）", ["git", "add", "-A"], False),
            Step("コミット（手動）", ["git", "commit", "-m", f"feat: {title}"], False),
            Step("プッシュ（手動）", ["git", "push", "-u", "origin", branch_name], False),
            Step("PR 作成（手動）", ["gh", "pr", "create", "--fill"], False),
        ]
    )
    next_commands = [
        f"git switch -c {branch_name} {base}",
        f"git apply {patch.path}" if patch else "# パッチを用意して git apply <patch>",
        " ".join(test) if test else "# テストコマンドを指定",
        "git add -A",
        f'git commit -m "feat: {title}"',
        f"git push -u origin {branch_name}",
        "gh pr create --fill",
    ]

    return CodingPlan(
        task=task_text,
        source=source,
        issue=issue,
        state=state,
        branch=branch_name,
        patch=patch,
        test_command=test,
        steps=steps,
        warnings=warnings,
        next_commands=next_commands,
        ready=ready,
        design=design,
    )


def apply_plan(plan: CodingPlan) -> dict:
    if not plan.ready:
        detail = " / ".join(plan.warnings) or "plan が ready ではありません"
        raise CodingError(f"apply できません: {detail}")
    if plan.patch is None:
        raise CodingError("apply には --patch が必要です")
    repo = plan.state.repo

    state = read_state(repo, plan.state.base)
    if not state.clean:
        raise CodingError("worktree に未コミットの変更があるため apply できません")
    if not state.base_exists:
        raise CodingError(f"base ブランチが見つかりません: {plan.state.base}")
    branch_check = _run(["git", "rev-parse", "--verify", "--quiet", plan.branch], cwd=repo)
    if branch_check.returncode == 0:
        raise CodingError(f"ブランチが既に存在します: {plan.branch}")

    switch = _run(["git", "switch", "-c", plan.branch, plan.state.base], cwd=repo)
    if switch.returncode != 0:
        raise CodingError(f"ブランチ作成に失敗しました: {_clip(switch.stderr)}")

    apply_result = _run(["git", "apply", "--", plan.patch.path or ""], cwd=repo)
    if apply_result.returncode != 0:
        raise CodingError(
            f"パッチ適用に失敗しました（ブランチ {plan.branch} は作成済みです）: "
            f"{_clip(apply_result.stderr)}"
        )

    test_result = _run(list(plan.test_command), cwd=repo, timeout=APPLY_TIMEOUT_SEC)
    status = _run(["git", "status", "--porcelain"], cwd=repo)
    diff_stat = _run(["git", "diff", "--stat"], cwd=repo)
    changes = [line for line in status.stdout.splitlines() if line.strip()]
    tests_ok = test_result.returncode == 0
    return {
        "status": "applied" if tests_ok else "tests_failed",
        "branch": plan.branch,
        "base": plan.state.base,
        "patch": plan.patch.to_dict(),
        "tests": {
            "command": list(plan.test_command),
            "returncode": test_result.returncode,
            "output": _clip((test_result.stdout or "") + (test_result.stderr or "")),
        },
        "changes": changes,
        "diff_stat": diff_stat.stdout.strip(),
        "next_commands": plan.next_commands[-4:],
        "message": (
            "ブランチ作成・パッチ適用・テスト成功。commit / push / PR は手動です。"
            if tests_ok
            else "テストが失敗しました。変更は worktree に残しています。"
        ),
    }


def agent_status(repo_path: str | Path, *, base: str = DEFAULT_BASE) -> dict:
    repo = resolve_repo(repo_path)
    return read_state(repo, base).to_dict()
