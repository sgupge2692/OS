"""自然言語から書き込み操作案を作る（プレビューのみ・DB変更なし）。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from core.gui_write import WriteError, get_operation, normalize_payload

EXERCISES = {
    "ベンチ": "ベンチプレス",
    "ベンチプレス": "ベンチプレス",
    "スクワット": "スクワット",
    "デッドリフト": "デッドリフト",
}
WEEKDAYS = {"月曜": 0, "火曜": 1, "水曜": 2, "木曜": 3, "金曜": 4, "土曜": 5, "日曜": 6}

FITNESS_PATTERN = re.compile(
    r"(?P<exercise>ベンチプレス|ベンチ|スクワット|デッドリフト)"
    r".*?(?P<weight>\d+(?:\.\d+)?)\s*kg"
    r".*?(?P<reps>\d+)\s*回"
    r".*?(?P<sets>\d+)\s*セット"
)
STUDY_PATTERN = re.compile(r"(?P<course>[^\s、]+?)の\s*p?\d+")
PAGES_PATTERN = re.compile(r"p?(?P<start>\d+)\s*[〜～\-]\s*p?(?P<end>\d+)")
CAREER_PATTERN = re.compile(r"(?P<weekday>月曜|火曜|水曜|木曜|金曜|土曜|日曜)")

PROPOSAL_ID_PATTERN = re.compile(r"imp-[a-z0-9]+", re.IGNORECASE)
EXPERIMENT_ID_PATTERN = re.compile(
    r"exp-[a-z0-9]+|(?<![0-9a-zA-Z])[0-9a-f]{12,32}(?![0-9a-zA-Z])",
    re.IGNORECASE,
)
ADJUSTMENT_ID_PATTERN = re.compile(r"adj-[a-z0-9]+", re.IGNORECASE)
QUOTED_PATTERN = re.compile(r"[「『\"]([^」』\"]+)[」』\"]")

IMPROVEMENT_OPERATIONS = (
    (
        "improvement.experiment.start",
        re.compile(r"実験.*(開始|始め|始動)|(開始|始め|始動).*実験"),
        "proposal",
        "提案",
        ("ACCEPTED",),
    ),
    (
        "improvement.experiment.finish",
        re.compile(r"実験.*(終了|終わ|完了)|(終了|終わ|完了).*実験"),
        "experiment",
        "実験",
        ("RUNNING",),
    ),
    (
        "improvement.experiment.evaluate",
        re.compile(r"実験.*(評価|判定)|(評価|判定).*実験"),
        "experiment",
        "実験",
        ("COMPLETED",),
    ),
    (
        "improvement.plan.apply",
        re.compile(
            r"(計画|調整案|adj-[a-z0-9]+).*(適用|反映)"
            r"|(適用|反映).*(計画|調整案|adj-[a-z0-9]+)",
            re.IGNORECASE,
        ),
        "adjustment",
        "計画調整案",
        ("PROPOSED",),
    ),
    (
        "improvement.plan.reject",
        re.compile(
            r"(計画|調整案|adj-[a-z0-9]+).*(拒否|却下|見送)"
            r"|(拒否|却下|見送).*(計画|調整案|adj-[a-z0-9]+)",
            re.IGNORECASE,
        ),
        "adjustment",
        "計画調整案",
        ("PROPOSED",),
    ),
    (
        "improvement.proposal.accept",
        re.compile(
            r"(改善案|改善提案|提案|imp-[a-z0-9]+).*(採用|承認)"
            r"|(採用|承認).*(改善案|改善提案|提案|imp-[a-z0-9]+)",
            re.IGNORECASE,
        ),
        "proposal",
        "改善提案",
        ("PROPOSED",),
    ),
    (
        "improvement.proposal.reject",
        re.compile(
            r"(改善案|改善提案|提案|imp-[a-z0-9]+).*(拒否|却下|見送)"
            r"|(拒否|却下|見送).*(改善案|改善提案|提案|imp-[a-z0-9]+)",
            re.IGNORECASE,
        ),
        "proposal",
        "改善提案",
        ("PROPOSED",),
    ),
)


@dataclass
class ActionProposal:
    text: str
    kind: str | None = None
    payload: dict = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)
    questions: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    valid: bool = False
    domain_db_changed: bool = False

    def to_dict(self) -> dict:
        return {
            "text": self.text,
            "kind": self.kind,
            "payload": self.payload,
            "missing": self.missing,
            "questions": self.questions,
            "warnings": self.warnings,
            "valid": self.valid,
            "domain_db_changed": self.domain_db_changed,
        }


def _next_weekday(base: date, weekday: int) -> date:
    delta = (weekday - base.weekday()) % 7
    return base + timedelta(days=delta or 7)


def _finalize(proposal: ActionProposal) -> ActionProposal:
    if proposal.kind:
        try:
            spec = get_operation(proposal.kind)
            proposal.payload = normalize_payload(proposal.kind, proposal.payload)
            if proposal.missing:
                proposal.valid = False
            else:
                proposal.valid = True
                proposal.warnings.append(f"操作: {spec.kind} / リスク: {spec.risk}")
        except WriteError as exc:
            proposal.missing.append(str(exc))
            proposal.valid = False
    return proposal


def _quoted(text: str) -> str | None:
    match = QUOTED_PATTERN.search(text)
    return match.group(1).strip() if match else None


def _db_exists(data_root: str | Path | None) -> bool:
    return bool(data_root) and (Path(data_root).expanduser() / "improvement.db").exists()


def _improvement_items(target: str, data_root: str | Path | None) -> list[dict]:
    if not _db_exists(data_root):
        return []
    root = Path(data_root).expanduser()  # type: ignore[union-attr]
    try:
        from core.adaptive_planning import list_plan_adjustments
        from core.improvement_loop import list_experiments, list_proposals

        if target == "proposal":
            return list_proposals(root)
        if target == "experiment":
            return list_experiments(root)
        return list_plan_adjustments(root)
    except Exception:
        return []


def _item_id(target: str, item: dict) -> str:
    if target == "proposal":
        return str(item.get("proposal_id") or "")
    if target == "experiment":
        return str(item.get("experiment_id") or "")
    return str(item.get("adjustment_id") or "")


def _id_pattern(target: str) -> re.Pattern[str]:
    if target == "proposal":
        return PROPOSAL_ID_PATTERN
    if target == "experiment":
        return EXPERIMENT_ID_PATTERN
    return ADJUSTMENT_ID_PATTERN


def _find_target(target: str, text: str, data_root: str | Path | None) -> tuple[str | None, str | None]:
    explicit = _id_pattern(target).search(text)
    if explicit:
        return explicit.group(0), None
    if not _db_exists(data_root):
        return None, None
    items = _improvement_items(target, data_root)
    quoted = _quoted(text)
    if quoted:
        matches = [
            item
            for item in items
            if str(item.get("title") or "") == quoted or _item_id(target, item) == quoted
        ]
        if len(matches) == 1:
            return _item_id(target, matches[0]), None
        if len(matches) > 1:
            ids = ", ".join(_item_id(target, item) for item in matches[:5])
            return None, f"候補が複数あります。IDを指定してください: {ids}"
        return None, f"一致する対象が見つかりません: {quoted}"
    if len(items) == 1:
        return _item_id(target, items[0]), None
    if len(items) > 1:
        ids = ", ".join(_item_id(target, item) for item in items[:5])
        return None, f"候補が複数あります。IDを指定してください: {ids}"
    return None, None


def _check_target_status(
    target: str,
    target_id: str,
    required: tuple[str, ...],
    data_root: str | Path | None,
    label: str,
) -> str | None:
    if not _db_exists(data_root):
        return None
    items = _improvement_items(target, data_root)
    match = None
    candidate_id = target_id
    if target == "experiment" and target_id.lower().startswith("exp-"):
        candidate_id = target_id[4:]
    for item in items:
        item_id = _item_id(target, item)
        if item_id == target_id or item_id == candidate_id:
            match = item
            break
    if match is None:
        return f"{label}が見つかりません: {target_id}"
    status = str(match.get("status") or "")
    if required and status not in required:
        return (
            f"{target_id} は {status} のため実行できません"
            f"（必要な状態: {', '.join(required)}）"
        )
    return None


def _propose_improvement(
    text: str,
    base: date,
    proposal: ActionProposal,
    data_root: str | Path | None,
) -> bool:
    operation = None
    for kind, pattern, target, label, required in IMPROVEMENT_OPERATIONS:
        if pattern.search(text):
            operation = (kind, target, label, required)
            break
    if operation is None:
        return False
    kind, target, label, required = operation
    proposal.kind = kind
    target_id, resolution_error = _find_target(target, text, data_root)
    if resolution_error:
        proposal.questions.append(resolution_error)
        proposal.missing.append(f"{target}_id")
        return True

    payload: dict = {}
    if kind == "improvement.experiment.start":
        if target_id:
            payload["proposal_id"] = target_id
            payload["started_on"] = base.isoformat()
            duration = re.search(r"(\d+)\s*日(?:間)?", text)
            if duration:
                payload["duration_days"] = int(duration.group(1))
    elif kind == "improvement.experiment.finish":
        if target_id:
            payload["experiment_id"] = target_id
            payload["ended_on"] = base.isoformat()
    elif kind == "improvement.experiment.evaluate":
        if target_id:
            payload["experiment_id"] = target_id
    elif kind == "improvement.plan.apply":
        if target_id:
            payload["adjustment_id"] = target_id
            payload["today"] = base.isoformat()
    elif kind == "improvement.plan.reject":
        if target_id:
            payload["adjustment_id"] = target_id
    elif kind in ("improvement.proposal.accept", "improvement.proposal.reject"):
        if target_id:
            payload["proposal_id"] = target_id
    proposal.payload = payload

    if not target_id:
        proposal.questions.append(f"対象の{label}IDを指定してください。")
        proposal.missing.append(f"{target}_id")
        return True
    status_error = _check_target_status(target, target_id, required, data_root, label)
    if status_error:
        proposal.questions.append(status_error)
        proposal.missing.append("status")
        return True
    proposal.questions.append(f"{label} {target_id} に {kind} を適用してよろしいですか？")
    return True


def propose_action(
    text: str,
    *,
    today: date | None = None,
    data_root: str | Path | None = None,
) -> ActionProposal:
    cleaned = text.strip()
    proposal = ActionProposal(text=cleaned)
    base = today or date.today()
    if _propose_improvement(cleaned, base, proposal, data_root):
        return _finalize(proposal)
    matched = FITNESS_PATTERN.search(cleaned)
    if matched:
        sets = int(matched.group("sets"))
        raw = {
            "exercise": EXERCISES[matched.group("exercise")],
            "weight_kg": matched.group("weight"),
            "reps": matched.group("reps"),
            "performed_on": base.isoformat(),
            "notes": f"{sets}セット",
        }
        proposal.kind = "fitness.log_set"
        if sets > 1:
            proposal.warnings.append("1セット分の操作案です。全セットを記録するにはセットごとに操作案を作成してください")
        proposal.payload = raw
        proposal.questions.append(f"{raw['exercise']} {raw['weight_kg']}kg {raw['reps']}回でよろしいですか？")
    else:
        pages = PAGES_PATTERN.search(cleaned)
        if pages and ("勉強" in cleaned or "学習" in cleaned):
            course_match = STUDY_PATTERN.search(cleaned)
            course = course_match.group("course").split("は")[-1] if course_match else ""
            if not course or course in ("今日", "本日"):
                proposal.missing.append("course")
                proposal.questions.append("科目名を教えてください")
            else:
                proposal.kind = "study.task.add"
                proposal.payload = {
                    "course": course,
                    "title": f"p{pages.group('start')}〜p{pages.group('end')} を勉強する",
                    "due_on": base.isoformat(),
                }
                proposal.questions.append(f"{course} p{pages.group('start')}〜p{pages.group('end')} でよろしいですか？")
        else:
            weekday = CAREER_PATTERN.search(cleaned)
            if weekday and ("面接" in cleaned or "選考" in cleaned):
                target = _next_weekday(base, WEEKDAYS[weekday.group("weekday")])
                proposal.kind = "career.task.add"
                proposal.payload = {"title": "面接", "due_on": target.isoformat()}
                proposal.questions.append(f"{target.isoformat()}（{weekday.group('weekday')}）でよろしいですか？")
            else:
                proposal.questions.append("操作を特定できませんでした。記録したい内容（学習・筋トレ・就活）を明示してください")
    return _finalize(proposal)
