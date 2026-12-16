"""自然言語から書き込み操作案を作る（プレビューのみ・DB変更なし）。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta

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


def propose_action(text: str, *, today: date | None = None) -> ActionProposal:
    cleaned = text.strip()
    proposal = ActionProposal(text=cleaned)
    base = today or date.today()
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
