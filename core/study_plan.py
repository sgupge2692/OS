"""学習計画の決定論的生成。

外部 LLM を使わず、ページ数・試験日・1日の時間・難易度・休日から
日別の学習/復習計画を作る。永続化は `core.study.StudyStore` が担当する。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, timedelta

from core.study import StudyError

DIFFICULTY_RATES = {
    "easy": 2.0,
    "normal": 3.0,
    "hard": 5.0,
}
REVIEW_EVERY = 4
REVIEW_MINUTES = 20
PLAN_KINDS = ("study", "review")


class PlanError(StudyError):
    """学習計画の入力・生成の失敗。"""


@dataclass(frozen=True)
class PlanDay:
    date: str
    kind: str
    start_page: int | None
    end_page: int | None
    pages: int
    estimated_minutes: int
    review_of: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {
            "date": self.date,
            "kind": self.kind,
            "start_page": self.start_page,
            "end_page": self.end_page,
            "pages": self.pages,
            "estimated_minutes": self.estimated_minutes,
            "review_of": list(self.review_of),
        }


@dataclass
class StudyPlanResult:
    course: str
    start_page: int
    end_page: int
    exam_on: str
    from_date: str
    daily_minutes: int
    difficulty: str
    rest_weekdays: tuple[int, ...]
    days: list[PlanDay] = field(default_factory=list)
    material: str | None = None
    current_page: int | None = None
    total_pages: int = 0
    remaining_pages: int = 0
    scheduled_pages: int = 0
    shortfall_pages: int = 0
    study_days: int = 0
    review_days: int = 0

    def to_dict(self) -> dict:
        return {
            "course": self.course,
            "material": self.material,
            "start_page": self.start_page,
            "end_page": self.end_page,
            "exam_on": self.exam_on,
            "from_date": self.from_date,
            "daily_minutes": self.daily_minutes,
            "difficulty": self.difficulty,
            "rest_weekdays": list(self.rest_weekdays),
            "current_page": self.current_page,
            "total_pages": self.total_pages,
            "remaining_pages": self.remaining_pages,
            "scheduled_pages": self.scheduled_pages,
            "shortfall_pages": self.shortfall_pages,
            "study_days": self.study_days,
            "review_days": self.review_days,
            "days": [day.to_dict() for day in self.days],
        }


def normalize_rest_weekdays(value: str | int | list[int] | tuple[int, ...] | None) -> tuple[int, ...]:
    if value is None or value == "":
        return ()
    if isinstance(value, int):
        items = [value]
    elif isinstance(value, str):
        items = [item.strip() for item in value.split(",") if item.strip()]
    else:
        items = list(value)

    days: list[int] = []
    for item in items:
        try:
            day = int(item)
        except (TypeError, ValueError) as e:
            raise PlanError(f"rest_days は曜日番号で指定してください: {item}") from e
        if not 1 <= day <= 7:
            raise PlanError(f"rest_days は 1-7 で指定してください: {day}")
        if day not in days:
            days.append(day)
    return tuple(sorted(days))


def _parse_date(value: str | date, field_name: str) -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError as e:
        raise PlanError(f"{field_name} は YYYY-MM-DD で指定してください: {value}") from e


def _estimate_minutes(pages: int, rate: float) -> int:
    return max(1, math.ceil(pages * rate))


def _day_range(start: date, end: date) -> list[date]:
    days: list[date] = []
    current = start
    while current <= end:
        days.append(current)
        current += timedelta(days=1)
    return days


def build_plan(
    *,
    course: str,
    start_page: int,
    end_page: int,
    exam_on: str | date,
    from_date: str | date | None = None,
    daily_minutes: int = 60,
    difficulty: str = "normal",
    rest_weekdays: str | int | list[int] | tuple[int, ...] | None = None,
    current_page: int | str | None = None,
    material: str | None = None,
    include_review: bool = True,
) -> StudyPlanResult:
    course_value = str(course or "").strip()
    if not course_value:
        raise PlanError("course は必須です")
    try:
        start = int(start_page)
        end = int(end_page)
    except (TypeError, ValueError) as e:
        raise PlanError("ページは整数で指定してください") from e
    if start < 0 or end < start:
        raise PlanError("ページ範囲が不正です")
    try:
        daily = int(daily_minutes)
    except (TypeError, ValueError) as e:
        raise PlanError("daily_minutes は整数で指定してください") from e
    if daily < 1:
        raise PlanError("daily_minutes は 1 以上で指定してください")
    if difficulty not in DIFFICULTY_RATES:
        raise PlanError(f"difficulty は {', '.join(DIFFICULTY_RATES)} から指定してください")

    exam = _parse_date(exam_on, "exam_on")
    first_day = _parse_date(from_date or date.today(), "from_date")
    rest = normalize_rest_weekdays(rest_weekdays)
    rate = DIFFICULTY_RATES[difficulty]

    current: int | None = None
    if current_page not in (None, ""):
        try:
            current = int(current_page)
        except (TypeError, ValueError) as e:
            raise PlanError("current_page は整数で指定してください") from e
        if current < 0:
            raise PlanError("current_page は 0 以上で指定してください")
        if current > end:
            current = end

    total_pages = end - start + 1
    if current is None:
        next_page = start
    else:
        next_page = max(start, current + 1)
    remaining = max(0, end - next_page + 1)

    available = [
        day
        for day in _day_range(first_day, exam - timedelta(days=1))
        if day.isoweekday() not in rest
    ]

    review_dates: set[date] = set()
    if include_review and len(available) >= REVIEW_EVERY + 2:
        for index in range(REVIEW_EVERY - 1, len(available), REVIEW_EVERY):
            review_dates.add(available[index])

    study_dates = [day for day in available if day not in review_dates]
    needed_days = min(len(study_dates), remaining)
    active_study_dates = study_dates[:needed_days]
    page_by_date: dict[date, tuple[int, int]] = {}
    if active_study_dates:
        base, extra = divmod(remaining, len(active_study_dates))
        capacity = max(1, int(daily // rate))
        offset = 0
        for index, day in enumerate(active_study_dates):
            pages = base + (1 if index < extra else 0)
            pages = min(pages, capacity)
            if pages < 0:
                pages = 0
            if pages == 0:
                continue
            start_at = next_page + offset
            end_at = start_at + pages - 1
            page_by_date[day] = (start_at, end_at)
            offset += pages

    study_entries: list[PlanDay] = []
    for day in sorted(page_by_date):
        start_at, end_at = page_by_date[day]
        pages = end_at - start_at + 1
        study_entries.append(
            PlanDay(
                date=day.isoformat(),
                kind="study",
                start_page=start_at,
                end_page=end_at,
                pages=pages,
                estimated_minutes=_estimate_minutes(pages, rate),
            )
        )

    entries: list[PlanDay] = list(study_entries)
    if include_review:
        for day in sorted(review_dates):
            prior = [entry for entry in study_entries if entry.date < day.isoformat()]
            if not prior:
                continue
            review_of = tuple(entry.date for entry in prior[-3:])
            entries.append(
                PlanDay(
                    date=day.isoformat(),
                    kind="review",
                    start_page=None,
                    end_page=None,
                    pages=0,
                    estimated_minutes=min(daily, max(10, REVIEW_MINUTES)),
                    review_of=review_of,
                )
            )
    entries.sort(key=lambda entry: entry.date)

    scheduled = sum(entry.pages for entry in study_entries)
    return StudyPlanResult(
        course=course_value,
        material=material,
        start_page=start,
        end_page=end,
        exam_on=exam.isoformat(),
        from_date=first_day.isoformat(),
        daily_minutes=daily,
        difficulty=difficulty,
        rest_weekdays=rest,
        current_page=current,
        total_pages=total_pages,
        remaining_pages=remaining,
        scheduled_pages=scheduled,
        shortfall_pages=max(0, remaining - scheduled),
        study_days=len(study_entries),
        review_days=sum(1 for entry in entries if entry.kind == "review"),
        days=entries,
    )


def today_entry(plan: StudyPlanResult, today: str | date | None = None) -> PlanDay | None:
    target = _parse_date(today or date.today(), "today").isoformat()
    for entry in plan.days:
        if entry.date == target:
            return entry
    return None
