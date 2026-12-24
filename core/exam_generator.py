"""ノート・過去問から試験問題を生成する決定論的ジェネレーター。

外部 API や LLM は使わない。入力に存在する定義・箇条書き・強調語・過去問の
Q/A だけを材料にし、出典のない問題は生成しない。DB への書き込みも行わない。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from core.config import Settings
from core.study import StudyError, StudyStore
from core.study_analytics import analyze
from core.university_paths import (
    UniversityLayoutError,
    course_dir_for,
    load_course_layouts,
    university_root_of,
)

BACKEND = "exam-v1"
MAX_SOURCE_BYTES = 2_000_000
MAX_QUESTIONS = 100
MAX_PER_SOURCE = 12
GENERIC_HEADINGS = {
    "概要",
    "キーワード",
    "要点",
    "抜粋",
    "目次",
    "文字起こし全文",
    "参考",
    "参考文献",
    "メモ",
}
TIMESTAMP_RE = re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?$")
DEFINITION_RE = re.compile(r"^(.{2,40}?)\s*[:：]\s*(.{8,})$")
BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
HEADING_RE = re.compile(r"^(#{2,6})\s+(.+?)\s*$")
BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.+?)\s*$")
DETAILS_RE = re.compile(r"<details\b[^>]*>.*?</details>", re.DOTALL | re.IGNORECASE)
PAST_MARKER_RE = re.compile(
    r"^\s*(?:\*\*)?(?P<key>Q\d*|Question|問題|問|A|Answer|解答|答え|答|Explanation|解説|説明)"
    r"(?:\*\*)?\s*[:：]\s*(?P<value>.*)$",
    re.IGNORECASE,
)
QUESTION_KEYS = {"q", "question", "問題", "問"}
ANSWER_KEYS = {"a", "answer", "解答", "答え", "答"}
EXPLANATION_KEYS = {"explanation", "解説", "説明"}


class ExamError(Exception):
    """試験問題の生成または保存の失敗。"""


class OutputExistsError(ExamError):
    """既存ファイルを上書きしようとした。"""


@dataclass(frozen=True)
class ExamQuestion:
    id: str
    kind: str
    question: str
    answer: str
    explanation: str
    tags: tuple[str, ...]
    source: str
    difficulty: str

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "kind": self.kind,
            "question": self.question,
            "answer": self.answer,
            "explanation": self.explanation,
            "tags": list(self.tags),
            "source": self.source,
            "difficulty": self.difficulty,
        }


@dataclass
class _Builder:
    course: str
    questions: list[ExamQuestion] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    seen: set[tuple[str, str]] = field(default_factory=set)

    def add(
        self,
        *,
        kind: str,
        question: str,
        answer: str,
        explanation: str,
        tags: tuple[str, ...],
        source: str,
        difficulty: str,
    ) -> None:
        question = _squash(question)
        answer = _squash(answer)
        if not question or not answer or not source:
            return
        key = (question, answer)
        if key in self.seen:
            return
        self.seen.add(key)
        digest = hashlib.sha256(
            f"{source}|{kind}|{question}|{answer}".encode()
        ).hexdigest()[:10]
        self.questions.append(
            ExamQuestion(
                id=digest,
                kind=kind,
                question=question,
                answer=answer,
                explanation=_squash(explanation) or answer,
                tags=tags,
                source=source,
                difficulty=difficulty,
            )
        )


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", str(text)).strip()


def _answer_text(text: str) -> str:
    return _squash(text).lstrip("、。,:：;； ")


def _clip(text: str, limit: int) -> str:
    text = _squash(text)
    return text if len(text) <= limit else text[: max(limit - 1, 0)].rstrip() + "…"


def _tags(*parts: str | None) -> tuple[str, ...]:
    seen: list[str] = []
    for part in parts:
        value = _squash(part or "")
        if value and value not in seen:
            seen.append(value)
    return tuple(seen[:6])


def _read_source(path: Path) -> str:
    path = path.expanduser()
    if not path.exists():
        raise ExamError(f"入力ファイルが見つかりません: {path}")
    if not path.is_file():
        raise ExamError(f"入力がファイルではありません: {path}")
    if path.suffix.lower() not in {".md", ".markdown", ".txt"}:
        raise ExamError(f"未対応の形式です（.md/.markdown/.txt）: {path}")
    try:
        if path.stat().st_size > MAX_SOURCE_BYTES:
            raise ExamError(f"入力ファイルが大きすぎます（2MB 以下）: {path}")
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as e:
        raise ExamError(f"入力ファイルを UTF-8 で読めません: {path}") from e
    except OSError as e:
        raise ExamError(f"入力ファイルを読めません: {path}: {e}") from e


read_source = _read_source


def _parse_past_exam(text: str, source: str, builder: _Builder, course: str) -> None:
    fields: dict[str, list[str]] = {}
    active: str | None = None
    found = 0

    def flush() -> None:
        nonlocal fields, active, found
        question = "\n".join(fields.get("question", [])).strip()
        answer = "\n".join(fields.get("answer", [])).strip()
        explanation = "\n".join(fields.get("explanation", [])).strip()
        if question and answer:
            builder.add(
                kind="past_exam",
                question=question,
                answer=answer,
                explanation=explanation or f"出典: {source}",
                tags=_tags(course, "過去問"),
                source=source,
                difficulty="past",
            )
            found += 1
        fields = {}
        active = None

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            if active:
                fields.setdefault(active, []).append("")
            continue
        if set(line) <= {"-", "*"} and len(line) >= 3:
            flush()
            continue
        match = PAST_MARKER_RE.match(line)
        if not match:
            if active:
                fields.setdefault(active, []).append(line)
            continue
        key = match.group("key").lower()
        key = re.sub(r"\d+$", "", key)
        if key in QUESTION_KEYS:
            if fields.get("question") and fields.get("answer"):
                flush()
            active = "question"
        elif key in ANSWER_KEYS:
            active = "answer"
        elif key in EXPLANATION_KEYS:
            active = "explanation"
        else:
            active = None
            continue
        value = match.group("value").strip()
        if value:
            fields.setdefault(active, []).append(value)

    flush()
    if found == 0:
        builder.warnings.append(
            f"過去問の Q/A を解析できませんでした（Q:/A: / 問:/答: 形式が必要）: {source}"
        )


def _note_question(
    builder: _Builder,
    *,
    course: str,
    source: str,
    heading: str | None,
    line: str,
) -> None:
    body = _squash(BOLD_RE.sub(r"\1", line))
    if len(body) < 12:
        return

    definition_term: str | None = None
    definition = DEFINITION_RE.match(body)
    if definition:
        term = _squash(definition.group(1)).strip(" -")
        detail = _answer_text(definition.group(2))
        if (
            2 <= len(term) <= 40
            and len(detail) >= 8
            and not TIMESTAMP_RE.match(term)
            and not term.startswith(("http://", "https://"))
        ):
            definition_term = term
            builder.add(
                kind="definition",
                question=f"「{term}」を説明せよ。",
                answer=detail,
                explanation=f"出典: {source}" + (f" / {heading}" if heading else ""),
                tags=_tags(course, heading, term),
                source=source,
                difficulty="medium" if len(detail) >= 40 else "easy",
            )
            builder.add(
                kind="term",
                question=f"次の説明に当てはまる用語を答えよ。\n{_clip(detail, 240)}",
                answer=term,
                explanation=f"出典: {source}" + (f" / {heading}" if heading else ""),
                tags=_tags(course, heading, term),
                source=source,
                difficulty="easy",
            )

    about = re.match(r"^(.{2,30}?)とは(.{10,})$", body)
    if about:
        term = _squash(about.group(1))
        detail = _answer_text(about.group(2))
        if not TIMESTAMP_RE.match(term):
            builder.add(
                kind="definition",
                question=f"「{term}」とは何か。",
                answer=detail,
                explanation=f"出典: {source}" + (f" / {heading}" if heading else ""),
                tags=_tags(course, heading, term),
                source=source,
                difficulty="medium",
            )

    for raw_term in BOLD_RE.findall(line):
        term = _squash(raw_term).strip(":")
        if not (2 <= len(term) <= 40) or TIMESTAMP_RE.match(term):
            continue
        if term in GENERIC_HEADINGS or term.startswith(("http://", "https://")):
            continue
        if term == definition_term:
            continue
        if body.count(term) == 0:
            continue
        cloze = body.replace(term, "____")
        if cloze.count("____") == 0 or len(cloze) < 15:
            continue
        builder.add(
            kind="cloze",
            question=f"次の空欄を埋めよ。\n{_clip(cloze, 240)}",
            answer=term,
            explanation=f"出典: {source}" + (f" / {heading}" if heading else ""),
            tags=_tags(course, heading),
            source=source,
            difficulty="easy",
        )
        break


def _parse_notes(text: str, source: str, builder: _Builder, course: str) -> None:
    text = DETAILS_RE.sub("", text)
    heading: str | None = None
    produced_before = len(builder.questions)

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        header = HEADING_RE.match(line)
        if header:
            value = _squash(header.group(2)).strip("# ")
            heading = None if value in GENERIC_HEADINGS else value
            continue
        if line.startswith("<") or line.startswith("```"):
            continue
        bullet = BULLET_RE.match(line)
        if bullet:
            _note_question(
                builder,
                course=course,
                source=source,
                heading=heading,
                line=bullet.group(1),
            )
        elif heading and len(line) >= 12 and not line.startswith(("#", "|", ">")):
            _note_question(
                builder,
                course=course,
                source=source,
                heading=heading,
                line=line,
            )

    if len(builder.questions) - produced_before > MAX_PER_SOURCE:
        del builder.questions[produced_before + MAX_PER_SOURCE :]
    if len(builder.questions) == produced_before:
        builder.warnings.append(
            f"ノートから問題を生成できませんでした（定義・箇条書き・強調語が必要）: {source}"
        )


def _load_course(settings: Settings, selector: str) -> tuple[str, str]:
    value = str(selector).strip()
    if not value:
        raise ExamError("科目を指定してください")
    if "/" in value or "\\" in value or value in {".", ".."}:
        raise ExamError("科目名にパス区切りは使えません")

    name = value
    slug = value
    if settings.courses_file.exists():
        try:
            data = json.loads(settings.courses_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            raise ExamError(f"科目設定を読めません: {settings.courses_file}: {e}") from e
        courses = data.get("courses") if isinstance(data, dict) else None
        if isinstance(courses, list):
            for course in courses:
                if not isinstance(course, dict):
                    continue
                course_name = str(course.get("name", "")).strip()
                course_slug = str(course.get("slug", "")).strip()
                if value in {course_name, course_slug}:
                    name = course_name or value
                    slug = course_slug or value
                    break
    return name, slug


def course_dir(settings: Settings, selector: str) -> tuple[Path, str, str]:
    name, slug = _load_course(settings, selector)
    try:
        directory = course_dir_for(settings, slug)
    except UniversityLayoutError as e:
        raise ExamError(f"科目フォルダの設定が不正です: {e}") from e
    return directory, name, slug


def list_courses(settings: Settings) -> list[dict]:
    """問題生成に使える科目とソース件数を返す。"""
    entries: dict[str, dict] = {}
    if settings.courses_file.exists():
        try:
            data = json.loads(settings.courses_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
        courses = data.get("courses") if isinstance(data, dict) else None
        if isinstance(courses, list):
            for course in courses:
                if not isinstance(course, dict):
                    continue
                slug = str(course.get("slug", "")).strip()
                if not slug:
                    continue
                entries[slug] = {
                    "name": str(course.get("name") or slug),
                    "slug": slug,
                }
    try:
        layouts = load_course_layouts(settings)
    except UniversityLayoutError as e:
        raise ExamError(f"科目フォルダの設定が不正です: {e}") from e
    root = university_root_of(settings)
    if layouts:
        for slug in layouts:
            if slug not in entries:
                entries[slug] = {"name": slug, "slug": slug}
    elif root.exists():
        for directory in sorted(root.iterdir()):
            if not directory.is_dir() or directory.name in entries:
                continue
            entries[directory.name] = {"name": directory.name, "slug": directory.name}

    result = []
    for slug, entry in sorted(entries.items(), key=lambda item: item[1]["name"]):
        try:
            directory = course_dir_for(settings, slug, layouts=layouts)
        except UniversityLayoutError:
            continue
        notes = directory / "notes"
        exams = directory / "exams"
        note_count = len(list(notes.glob("*.md"))) if notes.exists() else 0
        exam_count = (
            sum(
                1
                for path in exams.rglob("*")
                if path.is_file()
                and path.suffix.lower() in {".md", ".markdown", ".txt"}
                and "generated" not in path.parts
            )
            if exams.exists()
            else 0
        )
        result.append(
            {
                "name": entry["name"],
                "slug": slug,
                "notes": note_count,
                "past_exams": exam_count,
            }
        )
    return result


def discover_sources(
    settings: Settings,
    course: str,
    *,
    notes: list[Path] | None = None,
    past_exams: list[Path] | None = None,
) -> dict:
    directory, name, slug = course_dir(settings, course)
    notes_paths = list(notes or [])
    past_paths = list(past_exams or [])
    generated_dir = directory / "exams" / "generated"

    if not notes_paths:
        notes_dir = directory / "notes"
        if notes_dir.exists():
            notes_paths = sorted(
                path for path in notes_dir.glob("*.md") if path.is_file()
            )
    if not past_paths:
        exams_dir = directory / "exams"
        if exams_dir.exists():
            for path in sorted(exams_dir.rglob("*")):
                if not path.is_file() or generated_dir in path.parents:
                    continue
                if path.suffix.lower() in {".md", ".markdown", ".txt"}:
                    past_paths.append(path)

    return {
        "course": name,
        "slug": slug,
        "dir": directory,
        "notes": notes_paths,
        "past_exams": past_paths,
    }


def generate_exam(
    *,
    course: str,
    notes: list[tuple[str, str]] | None = None,
    past_exams: list[tuple[str, str]] | None = None,
    limit: int = 30,
    now: datetime | None = None,
) -> dict:
    try:
        limit_value = int(limit)
    except (TypeError, ValueError) as e:
        raise ExamError("limit は整数で指定してください") from e
    if not 1 <= limit_value <= MAX_QUESTIONS:
        raise ExamError(f"limit は 1-{MAX_QUESTIONS} で指定してください")

    builder = _Builder(course=course)
    note_sources = notes or []
    past_sources = past_exams or []
    if not note_sources and not past_sources:
        raise ExamError("ノートまたは過去問を1つ以上指定してください")

    for source, text in past_sources:
        _parse_past_exam(text, source, builder, course)
    for source, text in note_sources:
        _parse_notes(text, source, builder, course)

    if not builder.questions:
        raise ExamError(
            "問題を生成できませんでした。ノートには見出し・定義・箇条書き・強調語を、"
            "過去問には Q:/A: 形式を含めてください。"
        )

    questions = builder.questions[:limit_value]
    tag_counts: dict[str, int] = {}
    for question in questions:
        for tag in question.tags:
            tag_counts[tag] = tag_counts.get(tag, 0) + 1

    generated_at = (now or datetime.now().astimezone()).isoformat(timespec="seconds")
    return {
        "backend": BACKEND,
        "course": course,
        "generated_at": generated_at,
        "sources": {
            "notes": [source for source, _ in note_sources],
            "past_exams": [source for source, _ in past_sources],
        },
        "counts": {
            "questions": len(questions),
            "by_kind": _counts_by(questions, "kind"),
            "by_difficulty": _counts_by(questions, "difficulty"),
            "by_tag": dict(sorted(tag_counts.items(), key=lambda item: (-item[1], item[0]))),
        },
        "questions": [question.to_dict() for question in questions],
        "warnings": builder.warnings,
    }


def _counts_by(questions: list[ExamQuestion], attr: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for question in questions:
        value = str(getattr(question, attr))
        counts[value] = counts.get(value, 0) + 1
    return dict(sorted(counts.items()))


def weakness_analysis(
    settings: Settings,
    *,
    course: str,
    exam: dict,
    days: int = 14,
    today: str | date | None = None,
) -> dict:
    database = settings.data_root / "study.db"
    base = {
        "basis": "study_analytics",
        "practice_history": "unavailable",
        "items": [],
        "recommendations": [],
        "warnings": [
            "解答履歴は保存していないため、正答率ベースの弱点分析は行いません。"
        ],
    }
    if not database.exists():
        base["warnings"].append("study.db がないため、学習記録ベースの弱点候補はありません。")
        return base

    try:
        result = analyze(
            StudyStore(database, readonly=True),
            days=days,
            course=course,
            today=today,
        )
    except StudyError as e:
        base["warnings"].append(f"学習分析を実行できませんでした: {e}")
        return base

    items: list[dict] = []
    for exam_item in result.get("exams") or []:
        if exam_item.get("course") != course:
            continue
        severity = "high" if exam_item.get("days_left", 999) <= 14 else "medium"
        reason = f"試験まで {exam_item.get('days_left')} 日"
        if exam_item.get("shortfall_pages"):
            reason += f" / 計画不足 {exam_item.get('shortfall_pages')} ページ"
        items.append(
            {
                "area": course,
                "severity": severity,
                "reason": reason,
                "source": "exams",
            }
        )

    for task in (result.get("tasks") or {}).get("overdue") or []:
        if task.get("course") != course:
            continue
        items.append(
            {
                "area": course,
                "severity": "high",
                "reason": f"期限切れタスク: {task.get('title')}",
                "source": "tasks",
            }
        )

    course_stats = next(
        (item for item in result.get("by_course") or [] if item.get("course") == course),
        None,
    )
    if course_stats is None:
        items.append(
            {
                "area": course,
                "severity": "medium",
                "reason": f"直近{days}日の学習記録がありません",
                "source": "sessions",
            }
        )

    tag_counts = (exam.get("counts") or {}).get("by_tag") or {}
    for tag, count in list(tag_counts.items())[:5]:
        if tag == course:
            continue
        items.append(
            {
                "area": tag,
                "severity": "info",
                "reason": f"生成問題 {count} 件（出題タグ）",
                "source": "questions",
            }
        )

    base["items"] = items
    base["recommendations"] = list(result.get("recommendations") or [])
    base["warnings"].extend(result.get("warnings") or [])
    return base


def render_markdown(exam: dict, weakness: dict | None = None) -> str:
    lines = [
        f"# 試験問題: {exam.get('course')}",
        "",
        f"- 生成日時: {exam.get('generated_at')}",
        f"- 問題数: {exam.get('counts', {}).get('questions', 0)}",
        f"- 方式: {exam.get('backend')}",
    ]
    sources = exam.get("sources") or {}
    notes = sources.get("notes") or []
    past = sources.get("past_exams") or []
    if notes:
        lines.append(f"- ノート: {', '.join(notes)}")
    if past:
        lines.append(f"- 過去問: {', '.join(past)}")
    lines.extend(["", "## 問題", ""])
    for index, question in enumerate(exam.get("questions") or [], start=1):
        lines.append(f"### Q{index}. [{question.get('kind')}]")
        lines.append("")
        lines.append(str(question.get("question", "")))
        tags = question.get("tags") or []
        if tags:
            lines.append("")
            lines.append(f"タグ: {', '.join(tags)}")
        lines.append("")

    lines.extend(["## 解答・解説", ""])
    for index, question in enumerate(exam.get("questions") or [], start=1):
        lines.append(f"### A{index}.")
        lines.append("")
        lines.append(f"**解答:** {question.get('answer', '')}")
        lines.append("")
        lines.append(f"**解説:** {question.get('explanation', '')}")
        lines.append("")
        lines.append(f"出典: `{question.get('source', '')}`")
        lines.append("")

    if weakness:
        lines.extend(["## 弱点候補", ""])
        items = weakness.get("items") or []
        if items:
            for item in items:
                lines.append(
                    f"- [{item.get('severity')}] {item.get('area')}: {item.get('reason')}"
                )
        else:
            lines.append("- 記録ベースの弱点候補はありません。")
        lines.append("")
        for recommendation in weakness.get("recommendations") or []:
            lines.append(f"- 提案: {recommendation}")
        if weakness.get("recommendations"):
            lines.append("")
        for warning in weakness.get("warnings") or []:
            lines.append(f"- 注意: {warning}")
        lines.append("")

    if exam.get("warnings"):
        lines.extend(["## 警告", ""])
        lines.extend(f"- {warning}" for warning in exam["warnings"])
        lines.append("")
    return "\n".join(lines)


def write_exam(path: Path, exam: dict, weakness: dict | None = None, *, force: bool = False) -> Path:
    target = path.expanduser()
    if target.exists() and not force:
        raise OutputExistsError(f"出力先が既に存在します（上書きしない）: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.suffix.lower() == ".json":
        content = json.dumps(
            {"exam": exam, "weakness": weakness},
            ensure_ascii=False,
            indent=2,
        ) + "\n"
    else:
        content = render_markdown(exam, weakness) + "\n"
    tmp = target.with_name(target.name + ".part")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(target)
    return target
